"""HTTP API for the browser-first permissions wizard.

This module exposes the W1/W2 steps-as-data over HTTP so the browser wizard can
render, run, and resume the same checklist as the CLI without duplicating step
definitions.
"""

from __future__ import annotations

import asyncio
import os
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse

from oncue.auth.feature_policy import get_feature_policy
from oncue.core import ai_services, ai_services_sync
from oncue.core.config import load_env, load_yaml
from oncue.core.env_names import env_name
from oncue.core.env_writer import read_env_value, set_env_var
from oncue.core.outbound_policy import tier_of
from oncue.core.paths import resolve_app_resource
from oncue.core.profile_docs import (
    MAX_PROFILE_CHARS,
    read_profile_raw,
    write_profile_document,
)
from oncue.websocket.hub_auth import require_token
from oncue.wizard.cli import _W1_STEP_IDS, get_steps
from oncue.wizard.detectors import provider_key_env
from oncue.wizard.meter import websocket_emitter
from oncue.wizard.serialize import get_step_descriptors
from oncue.wizard.state import WizardState, load_state, save_state
from oncue.wizard.steps import StepResult

router = APIRouter()

_LICENSE_ENV = "ONCUE_LICENSE"
# Below this a pasted value is almost certainly a paste error, not a real key.
_MIN_PROVIDER_KEY_LEN = 8
_MIN_LICENSE_LEN = 8
# Defensive ceiling on a saved profile doc -- generous for a hand-written
# "what I already know / what I sell / my method" doc; INSIGHT_PROFILE_MAX_CHARS
# (default 4000) is the separate, much smaller cap applied when the profile is
# loaded into a deep-lane prompt (core/profile_docs.py::load_profile_context).
_MAX_PROFILE_INPUT_CHARS = 200_000


def _result_to_dict(result: StepResult) -> dict[str, Any]:
    return {
        "ok": result.ok,
        "message": result.message,
        "details": result.details,
    }


def _state_to_dict(state: WizardState) -> dict[str, Any]:
    return {
        "completed": state.completed,
        "results": state.results,
        "env_written": state.env_written,
    }


@router.get("/api/v1/wizard/steps")
async def get_wizard_steps() -> dict[str, Any]:
    """Return the ordered step list with license-gating metadata."""

    policy = get_feature_policy()
    return {
        "tier": policy.current_tier(),
        "steps": get_step_descriptors(policy),
    }


@router.get("/api/v1/wizard/state")
async def get_wizard_state() -> dict[str, Any]:
    """Return the persisted wizard resume state."""

    return _state_to_dict(load_state())


@router.post("/api/v1/wizard/restart", dependencies=[Depends(require_token)])
async def restart_wizard() -> dict[str, Any]:
    """Clear persisted wizard state and return a fresh state."""

    state = WizardState()
    save_state(state)
    return _state_to_dict(state)


def _find_step(step_id: str) -> Any:
    """Look up a step object by id from the active step list."""

    for step in get_steps():
        if step.step_id == step_id:
            return step
    return None


def _run_step_sync(step_id: str, loop: asyncio.AbstractEventLoop | None = None) -> StepResult:
    """Run a single wizard step synchronously, persisting the outcome.

    This runs on a worker thread so the hub event loop stays responsive.
    ``loop`` is the hub event loop; it is forwarded to the WebSocket meter
    emitter so dBFS samples can be broadcast without blocking the worker.
    """

    step = _find_step(step_id)
    if step is None:
        return StepResult(
            ok=False,
            message=f"Onbekende wizard stap '{step_id}'.",
            details={"error": "unknown_step"},
        )

    state = load_state()

    if step_id == "doctor":
        step_list = get_steps()
        w1_steps = [s.step_id for s in step_list if s.step_id in _W1_STEP_IDS]
        detectors = {s.step_id: s.auto_detect for s in step_list if s.step_id in _W1_STEP_IDS}
        prior_results = {
            sid: StepResult(
                ok=res.get("ok", False),
                message=res.get("message", ""),
                details=res.get("details", {}),
            )
            for sid, res in state.results.items()
        }
        result = step.auto_detect(prior_results, steps=w1_steps, detectors=detectors)
    else:
        emitter = None
        if loop is not None and step.needs_meter and step.proof is not None:
            emitter = websocket_emitter(loop)
        result = step.run(emitter=emitter)

    state.mark_completed(step_id, _result_to_dict(result))
    save_state(state)
    return result


@router.post("/api/v1/wizard/run/{step_id}", dependencies=[Depends(require_token)])
async def run_wizard_step(step_id: str, request: Request) -> JSONResponse:
    """Run one wizard step and return its result.

    For the microphone step the proof streams live dBFS samples over the
    ``/ws/wizard`` channel; the browser should subscribe before calling this
    endpoint.
    """

    # FastAPI path parameters are decoded strings; keep them URL-safe.
    if not step_id or "/" in step_id:
        raise HTTPException(status_code=400, detail="Invalid step_id")

    loop = asyncio.get_running_loop()
    result = await asyncio.to_thread(_run_step_sync, step_id, loop)
    return JSONResponse(content={"step_id": step_id, **_result_to_dict(result)})


# ---------------------------------------------------------------------------
# .env key entry — let a non-technical user paste their provider key + license
# key in the browser instead of hand-editing .env. Both write via the safe
# upsert writer (core.env_writer) and take effect in this process immediately.
# ---------------------------------------------------------------------------


def _configured_provider() -> str | None:
    """Resolve the active LLM provider from env/.env (lower-cased), or None."""

    load_env()
    provider = read_env_value("LLM_PROVIDER")
    return provider.strip().lower() if provider and provider.strip() else None


def _provider_config() -> dict[str, Any]:
    """The ``providers`` mapping of config/llm_models.yaml (the setup-step choices).

    A missing or malformed config raises (``load_yaml``); only a valid mapping
    with a non-mapping root is treated as "no providers".
    """

    providers = load_yaml(resolve_app_resource("config/llm_models.yaml")).get("providers")
    return providers if isinstance(providers, dict) else {}


def _default_model(provider: str) -> str | None:
    """First model listed for ``provider`` in ``config/llm_models.yaml``, or None.

    A missing or malformed config raises (``load_yaml``), never reads as "none".
    """

    entry = _provider_config().get(provider)
    models = entry.get("models") if isinstance(entry, dict) else None
    return next((m for m in models if isinstance(m, str) and m.strip()), None) if isinstance(models, list) else None


async def _read_json(request: Request) -> dict[str, Any]:
    try:
        data = await request.json()
    except Exception:  # noqa: BLE001 — any malformed body is just "no fields"
        return {}
    return data if isinstance(data, dict) else {}


def _persist_env_var(key: str, value: str) -> None:
    """Write ``key`` to .env and make it live for the running process.

    Updating ``os.environ`` here means the just-pasted key is effective for the
    current server without a restart (the detector/health-check read
    ``os.getenv`` at start_call). The value is never logged.
    """

    set_env_var(key, value)
    os.environ[key] = value


@router.get("/api/v1/wizard/config")
async def get_wizard_config() -> dict[str, Any]:
    """Report which .env keys the first-run wizard still needs.

    Returns only presence booleans and env-var names — never a secret value —
    so the browser can label the provider-key field and hide it for providers
    that need no key.
    """

    provider = _configured_provider()
    key_env = provider_key_env(provider) if provider else None
    provider_needs_key = provider is not None and key_env is not None
    key_present = bool(read_env_value(key_env)) if key_env else False
    return {
        "provider": provider,
        "provider_key_env": key_env,
        "provider_needs_key": provider_needs_key,
        "provider_key_present": key_present if provider_needs_key else True,
        "license_present": bool(read_env_value(env_name(_LICENSE_ENV, read_env_value))),
    }


#: Every provider the LLM client supports (see wizard.detectors.provider_key_env).
PROVIDER_IDS: tuple[str, ...] = (
    "openrouter",
    "gemini",
    "groq",
    "openai",
    "azure",
    "ollama",
    "vertex",
)


def provider_choices() -> list[dict[str, Any]]:
    """The provider picker model: only providers with a models list in config.

    openai/groq/gemini keep working for existing .env files (they stay in
    ``PROVIDER_IDS`` for validation) but are not offered here, because
    config/llm_models.yaml intentionally has no setup entry for them.
    """

    return [
        {
            "id": provider,
            "key_env": provider_key_env(provider),
            "needs_key": provider_key_env(provider) is not None,
            "tier": tier_of(provider),  # the privacy gate's own rule, for the form's tag
        }
        for provider, entry in _provider_config().items()
        if isinstance(entry, dict) and isinstance(entry.get("models"), list) and entry["models"]
    ]


def provider_options() -> dict[str, Any]:
    """The provider picker state, including which key (if any) is present."""

    provider = _configured_provider()
    key_env = provider_key_env(provider) if provider else None
    key_present = bool(read_env_value(key_env)) if key_env else provider is not None
    return {
        "provider": provider,
        "key_env": key_env,
        "key_present": key_present,
        "options": provider_choices(),
    }


class _RefusedError(Exception):
    """A save the register refuses; carries the response, never a key."""

    def __init__(self, status: int, reason: str, message: str) -> None:
        super().__init__(reason)
        self.response = {"ok": False, "status": status, "reason": reason, "message": message}


_REQUIRED_FIELDS = {
    "azure": ("endpoint", "endpoint_required", "Vul AZURE_OPENAI_ENDPOINT in .env in voordat je Azure kiest."),
    "vertex": ("project", "project_required", "Vul GCP_PROJECT in .env in voordat je Vertex kiest."),
}


def _unavailable() -> _RefusedError:
    """A fresh refusal per use: callers pop ``status`` from the response dict, so none is shared."""
    return _RefusedError(409, "register_unavailable", "De AI-instelling kon niet worden gelezen.")


def _register_default() -> dict[str, str] | None:
    """The register's default service; no file or an unreadable one refuses (never a new register)."""
    if not ai_services._path().exists():
        raise _unavailable()
    try:
        data = ai_services.load()
    except ai_services.AIServicesFileError:
        raise _unavailable() from None
    return next((s for s in data["services"] if s["id"] == data["default"]), None)


def _active_provider() -> str | None:
    """The provider that is active now: the register's default, else the mirrored name."""
    try:
        default = _register_default()
    except _RefusedError:
        return _configured_provider()
    return default["kind"] if default else None


def _new_fields(kind: str, model: str) -> dict[str, str]:
    """Fields of a new service from the mirrored ``.env`` names, with the defaults ``build_client`` uses."""

    fields = {"model": model}
    for field, name in ai_services_sync.ENV_FIELDS.get(kind, {}).items():
        fields[field] = ai_services_sync._setting(name) or ai_services_sync._FIELD_DEFAULTS.get(field, "")
    required = _REQUIRED_FIELDS.get(kind)
    if required and not fields[required[0]]:
        raise _RefusedError(400, required[1], required[2])
    return fields


def _write_through_register(kind: str, model: str | None, key: str | None) -> None:
    """Update the default's key, or add and default a service of ``kind``, in one transaction."""

    def change(data: dict[str, Any]) -> str:
        if not ai_services._path().exists():
            raise _unavailable()
        default = next((s for s in data["services"] if s["id"] == data["default"]), None)
        if default is not None and default["kind"] == kind:
            return default["id"]
        if kind in ai_services.MIGRATION_ONLY_KINDS:
            raise _RefusedError(400, "provider_not_offered", "Deze AI-service kan niet meer worden gekozen.")
        try:
            label = ai_services_sync._KIND_LABELS[kind]
            service_id = ai_services.add_offered_service(data, kind, label, _new_fields(kind, model or ""))
        except ai_services.AIServicesValidationError as exc:
            raise _RefusedError(400, "invalid_setting", f"Controleer de instelling in .env ({exc}).") from None
        data["default"] = service_id
        return service_id

    ai_services_sync.transact(change, key if key is not None else ai_services_sync.KEEP)


async def save_provider_key(value: str, *, provider: str | None = None) -> dict[str, Any]:
    """Validate and store a provider key (and optionally the provider itself).

    The one implementation behind the Live coach wizard endpoint and the
    notetaker's first-start card. ``provider`` is ``None`` for the existing
    endpoint, which writes the key of the already-configured provider; the
    first-start wizard passes a chosen provider so the picker can switch it.
    Key, register and the ``.env`` mirror change through the AI services
    register (``ai_services_sync.transact``); nothing here writes ``.env`` itself.

    Returns a JSON-ready mapping. ``status`` is the HTTP status the caller
    should send; every other field is safe to return to the page. The key
    value is never logged.
    """

    requested = (provider or "").strip().lower() or None
    configured = await asyncio.to_thread(_active_provider)
    target = requested or configured
    if not target:
        return {
            "ok": False,
            "status": 400,
            "reason": "provider_not_set",
            "message": "LLM_PROVIDER is niet ingesteld in .env.",
        }
    if target not in PROVIDER_IDS:
        return {
            "ok": False,
            "status": 400,
            "reason": "unknown_provider",
            "message": f"Onbekende provider '{target}'.",
        }
    key_env = provider_key_env(target)
    switching = requested is not None and requested != configured
    default_model = _default_model(target) if switching else None
    if switching and default_model is None:
        return {
            "ok": False,
            "status": 400,
            "reason": "no_default_model",
            "message": f"Provider '{target}' heeft geen standaardmodel in config/llm_models.yaml.",
        }
    if key_env is None:
        try:
            if switching:
                await asyncio.to_thread(_write_through_register, target, default_model, None)
            active_model = default_model or (await asyncio.to_thread(_register_default) or {}).get("model")
        except _RefusedError as refused:
            return refused.response
        except ai_services.AIServicesFileError:
            return _unavailable().response
        except OSError:
            return _save_failed(await asyncio.to_thread(_active_provider), None)
        return {
            "ok": True,
            "reason": "no_key_needed",
            "message": f"Provider '{target}' vereist geen API-sleutel in .env.",
            "provider": target,
            "key_env": None,
            "model": active_model,
        }

    value = value.strip()
    if not value:
        return {"ok": False, "status": 400, "reason": "key_required", "message": "Geef een API-sleutel op."}
    if len(value) < _MIN_PROVIDER_KEY_LEN:
        return {
            "ok": False,
            "status": 400,
            "reason": "key_too_short",
            "message": f"{key_env} lijkt te kort; controleer je API-sleutel.",
        }

    try:
        await asyncio.to_thread(_write_through_register, target, default_model, value)
        active_model = default_model or (await asyncio.to_thread(_register_default) or {}).get("model")
    except _RefusedError as refused:
        return refused.response
    except ai_services.AIServicesFileError:
        return _unavailable().response
    except OSError:
        return _save_failed(await asyncio.to_thread(_active_provider), key_env)
    return {
        "ok": True,
        "reason": "saved",
        "message": f"{key_env} opgeslagen in .env.",
        "provider": target,
        "key_env": key_env,
        "model": active_model,
    }


def _save_failed(provider: str | None, key_env: str | None) -> dict[str, Any]:
    """A failed .env write: report it and name the provider that stays active."""

    return {
        "ok": False,
        "status": 500,
        "reason": "save_failed",
        "message": "Opslaan in .env is mislukt.",
        "provider": provider,
        "key_env": key_env,
    }


@router.post("/api/v1/wizard/set-provider-key", dependencies=[Depends(require_token)])
async def set_provider_key(request: Request) -> JSONResponse:
    """Write the API key for the configured LLM provider to .env.

    Provider-agnostic: the target env var (``GEMINI_API_KEY`` /
    ``OPENAI_API_KEY`` / …) is derived from ``LLM_PROVIDER``, never hardcoded.
    """

    body = await _read_json(request)
    value = str(body.get("value", "")).strip()
    result = await save_provider_key(value)
    status = int(result.pop("status", 200))
    return JSONResponse(status_code=status, content=result)


@router.post("/api/v1/wizard/set-license", dependencies=[Depends(require_token)])
async def set_license(request: Request) -> JSONResponse:
    """Write the Pro license key (``ONCUE_LICENSE``) to .env."""

    body = await _read_json(request)
    value = str(body.get("value", "")).strip()

    if not value:
        return JSONResponse(
            status_code=400,
            content={"ok": False, "message": "Geef een licentiesleutel op."},
        )
    if len(value) < _MIN_LICENSE_LEN:
        return JSONResponse(
            status_code=400,
            content={"ok": False, "message": "Licentiesleutel lijkt te kort."},
        )

    await asyncio.to_thread(_persist_env_var, _LICENSE_ENV, value)
    return JSONResponse(
        content={
            "ok": True,
            "message": "Licentiesleutel opgeslagen in .env.",
            "key_env": _LICENSE_ENV,
        }
    )


# ---------------------------------------------------------------------------
# Verkopersprofiel — the persistent "what I already know, what I sell, my
# method" doc every deep-insight run loads (PR-D4). GET is unauthenticated,
# matching the other read-only wizard endpoints above (steps/state/config):
# the hub is localhost-only (invariant 4) and this is the operator's own
# profile text, not a secret like a provider or license key. POST requires a
# token like every other mutating wizard route.
# ---------------------------------------------------------------------------


@router.get("/api/v1/profile")
async def get_profile() -> dict[str, Any]:
    """Return the seller profile doc's current content for the wizard editor."""

    content = read_profile_raw()
    return {
        "content": content,
        "exists": bool(content.strip()),
        "max_chars": MAX_PROFILE_CHARS,
    }


@router.post("/api/v1/profile", dependencies=[Depends(require_token)])
async def set_profile(request: Request) -> JSONResponse:
    """Create or overwrite the seller profile doc."""

    body = await _read_json(request)
    content = str(body.get("content", ""))
    if len(content) > _MAX_PROFILE_INPUT_CHARS:
        return JSONResponse(
            status_code=400,
            content={
                "ok": False,
                "message": f"Profiel is te lang (max {_MAX_PROFILE_INPUT_CHARS} tekens).",
            },
        )
    await asyncio.to_thread(write_profile_document, content)
    return JSONResponse(content={"ok": True, "message": "Verkopersprofiel opgeslagen."})
