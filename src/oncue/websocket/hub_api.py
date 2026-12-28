"""HTTP API routes for the WebSocket hub."""

from __future__ import annotations

import asyncio
import logging
import os
import re
import signal as _signal_module
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, field_validator

from oncue.auth.email_capture import (
    LeadRequest,
    LeadResponse,
    capture_lead,
    check_lead_rate_limit,
)
from oncue.auth.feature_policy import get_feature_policy
from oncue.auth.license_format import FEATURE_IDS, FREE_FEATURES, TIER_FEATURES
from oncue.auth.startup_check import check_license_at_startup
from oncue.core import i18n
from oncue.core.autostart_monitor import get_active_monitor
from oncue.core.config import WebSocketConfig, load_env, load_yaml
from oncue.core.consent import consent_tier, consent_tracking_enabled
from oncue.core.feedback_store import HintFeedbackRecord, append_hint_feedback
from oncue.core.file_lock import LockHeldError
from oncue.core.measurement_signals import record_detection_correction
from oncue.core.paths import resolve_app_resource
from oncue.sample_aha import SampleAhaPlayer, default_sample_path, default_speed
from oncue.websocket import hub_core
from oncue.websocket.hub_auth import get_hub_token, require_token

_logger = logging.getLogger(__name__)

router = APIRouter()


class PhaseRequest(BaseModel):
    phase: str


class SampleAhaRequest(BaseModel):
    speed: float | None = None


# The demo's layer session: no recording behind it, so no session folder (plan 4.4, P6d).
SAMPLE_SESSION_ID = "sample-aha"
_sample_player: SampleAhaPlayer | None = None


@router.get("/api/status")
async def get_status() -> dict[str, str]:
    return {"state": hub_core.status_state()}


@router.get("/api/presets")
async def get_presets() -> JSONResponse:
    data = load_yaml(resolve_app_resource("config/presets.yaml"))
    presets = data.get("presets", data)
    if isinstance(presets, list):
        result = [item for item in presets if isinstance(item, dict)]
        return JSONResponse(content=result)
    if isinstance(presets, dict):
        result = []
        for name, preset in presets.items():
            if not isinstance(preset, dict):
                continue
            result.append({"name": name, **preset})
        return JSONResponse(content=result)
    raise HTTPException(status_code=500, detail="Invalid presets format")


@router.get("/api/llm-models")
async def get_llm_models() -> JSONResponse:
    data = load_yaml(resolve_app_resource("config/llm_models.yaml"))
    providers = data.get("providers")
    if not isinstance(providers, dict):
        raise HTTPException(status_code=500, detail="Invalid llm models format")
    result: dict[str, dict[str, Any]] = {}
    for provider_key, provider_config in providers.items():
        if not isinstance(provider_key, str) or not isinstance(provider_config, dict):
            continue
        label = provider_config.get("label", provider_key)
        models = provider_config.get("models", [])
        if not isinstance(models, list):
            models = []
        filtered_models = [model for model in models if isinstance(model, str) and model.strip()]
        result[provider_key] = {"label": str(label), "models": filtered_models}
    return JSONResponse(content={"providers": result})


@router.get("/api/config")
async def get_config() -> dict[str, Any]:
    load_env()
    ws_config = WebSocketConfig.from_env()
    return {
        "ws_host": ws_config.host,
        "ws_port": ws_config.port,
        "consent_tier": consent_tier(),
        "consent_tracking_enabled": consent_tracking_enabled(),
        # Single source of truth for the dashboard i18n mechanism (js/i18n.js):
        # mirrors the same LANGUAGE env var the backend catalog (core.i18n) reads.
        **i18n.language_config(),
        "can_switch_route": False,
    }


@router.get("/api/v1/auth/session-token")
async def get_session_token(request: Request) -> JSONResponse:
    """Return the hub token to the same-origin localhost dashboard."""

    host = request.url.hostname or ""
    origin = request.headers.get("origin", "")
    if host not in {"localhost", "127.0.0.1"}:
        raise HTTPException(status_code=403, detail="Forbidden")
    if origin and origin not in hub_core._ALLOWED_WS_ORIGINS:
        raise HTTPException(status_code=403, detail="Forbidden")
    return JSONResponse({"token": get_hub_token()})


@router.post("/api/start-call", dependencies=[Depends(require_token)])
async def start_call_api(request: Request) -> Any:
    payload = await request.json()
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="Expected JSON object")
    try:
        config = hub_core.extract_start_call_config(payload)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    missing = hub_core.missing_entitlements(config)
    if missing:
        # Canonical entitlement gate: reject a Pro-only config before any capture
        # or module starts. The audio factory degrades to Free as a second layer.
        return JSONResponse(
            status_code=403,
            content={"error": "feature_required", "feature": missing[0]},
        )
    runtime = getattr(request.app.state, "runtime", None)  # set by the one server only
    if runtime is not None:
        from oncue.server.start_call import start_coached_call

        return await start_coached_call(runtime, request.app.state.coach, config)
    async with hub_core._config_lock:
        hub_core.apply_start_call(config)
    await hub_core.broadcast("config", {"type": "start_call", "config": config})
    return {"status": "ok"}


@router.post("/api/sample-aha/start", dependencies=[Depends(require_token)])
async def sample_aha_start_api(request: Request, body: SampleAhaRequest | None = None) -> JSONResponse:
    """Start the curated sample-aha replay on top of the existing hub.

    Disables the real audio/transcription path and runs the detector + reports
    modules against a replayed transcript, so a first-time user sees pain points,
    objections and suggestions without configuring a microphone or LLM key.
    """
    global _sample_player
    if hub_core.call_active() or (_sample_player is not None and _sample_player.is_alive):
        raise HTTPException(status_code=409, detail="Sample already playing or call active")

    sample_path = Path(default_sample_path())
    if not sample_path.exists():
        raise HTTPException(
            status_code=404,
            detail=f"Sample not found: {sample_path}",
        )

    speed = body.speed if body is not None and body.speed is not None else default_speed()
    if speed <= 0:
        raise HTTPException(status_code=400, detail="speed must be positive")

    config = {
        "preset_name": "sales",
        "screen_mode": "single",
        "modules": {
            "talk_time": False,
            "transcript": False,
            "pain_points": True,
            "presentation": False,
            "post_call_report": True,
        },
        "llm": {"provider": "none", "model": ""},
        "transcript": {"backend": "whisper.cpp", "transcribe_self_live": False},
        "prospect": {"company": "Voorbeeld B.V.", "industry": "services"},
        "prospect_source": "blackhole",
    }

    try:
        validated = hub_core.extract_start_call_config({"config": config})
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    missing = hub_core.missing_entitlements(validated)
    if missing:
        return JSONResponse(
            status_code=403,
            content={"error": "feature_required", "feature": missing[0]},
        )

    async with hub_core._config_lock:
        hub_core.apply_start_call(validated)
    await hub_core.broadcast("config", {"type": "start_call", "config": validated})

    coach = getattr(request.app.state, "coach", None)
    if coach is not None:  # the one server: the detector runs in the Live coach layer, with no recording
        from oncue.__main__ import _parse_call_config
        from oncue.core.config import build_module_configs
        from oncue.server.layer_policy import ASSIST_LAYER, Refused

        call_config = _parse_call_config(validated)
        result = await coach.enable(
            call_config,
            build_module_configs(call_config),
            session_id=SAMPLE_SESSION_ID,
            source="manual",
            layer=ASSIST_LAYER,
            config=validated,
            attach_audio=False,
        )
        if isinstance(result, Refused):
            async with hub_core._config_lock:
                hub_core.apply_end_call()
            await hub_core.broadcast("config", {"type": "end_call"})
            raise HTTPException(status_code=403, detail=result.reason)

    ws_config = WebSocketConfig.from_env()
    _sample_player = SampleAhaPlayer(
        sample_path=sample_path,
        host=ws_config.host,
        port=ws_config.port,
        token=get_hub_token(),
        speed=speed,
    )
    _sample_player.start()

    return JSONResponse(
        {
            "status": "ok",
            "sample": sample_path.name,
            "speed": speed,
        }
    )


@router.post("/api/sample-aha/stop", dependencies=[Depends(require_token)])
async def sample_aha_stop_api(request: Request) -> dict[str, str]:
    """Stop a running sample-aha replay and end the call."""
    global _sample_player
    if _sample_player is not None:
        _sample_player.stop()
        _sample_player = None
    coach = getattr(request.app.state, "coach", None)
    if coach is not None and coach.session_id == SAMPLE_SESSION_ID:
        await coach.detach(off_reason="sample_stopped")
    async with hub_core._config_lock:
        hub_core.apply_end_call()
    await hub_core.broadcast("config", {"type": "end_call"})
    monitor = get_active_monitor()
    if monitor is not None:
        monitor.notify_call_ended()
    return {"status": "ok"}


@router.post("/api/end-call", dependencies=[Depends(require_token)])
async def end_call_api(request: Request) -> dict[str, str]:
    coach = getattr(request.app.state, "coach", None)
    if coach is not None and coach.session_id == SAMPLE_SESSION_ID:
        await coach.detach(off_reason="sample_stopped")
    runtime = getattr(request.app.state, "runtime", None)  # set by the one server only
    if runtime is not None:
        await runtime.controller.finalize()  # the one finalisation path (plan 1.7); idle is not an error
    async with hub_core._config_lock:
        hub_core.apply_end_call()
    await hub_core.broadcast("config", {"type": "end_call"})
    monitor = get_active_monitor()
    if monitor is not None:
        monitor.notify_call_ended()
    return {"status": "ok"}


class AutostartPromptRequest(BaseModel):
    prompt_id: str = ""
    layer: str | None = None
    mode: str | None = None


_MODE_TO_LAYER = {"notes": "notes", "coach": "notes_plus_assist"}
_mode_alias_logged = False


def _answered_layer(body: AutostartPromptRequest) -> str:
    """``layer``, else the old ``mode`` field (logged once), else notes."""
    global _mode_alias_logged
    if body.layer is not None:
        return body.layer
    if body.mode is None:
        return "notes"
    if body.mode not in _MODE_TO_LAYER:
        raise HTTPException(status_code=400, detail="Unknown mode")
    if not _mode_alias_logged:
        _mode_alias_logged = True
        _logger.warning("autostart confirm: the 'mode' field is deprecated, send 'layer' (notes, notes_plus_assist)")
    return _MODE_TO_LAYER[body.mode]


async def answer_prompt_yes(start: Any, prompt_id: str, layer: str) -> Any:
    """The one Yes for REST and the bar: the coach's start for the open prompt; ``layer`` is None when refused."""
    monitor = get_active_monitor()
    if monitor is None:
        return SimpleNamespace(layer=None, reason="no_pending_prompt")
    return await start(monitor, prompt_id, layer)


def answer_prompt_no(disarm: Callable[[], object] | None, prompt_id: str) -> bool:
    """The one No for REST and the bar: decline the open prompt, then disarm. False when it is not the open prompt."""
    monitor = get_active_monitor()
    if monitor is None or not monitor.decline_consent(prompt_id):
        return False
    if disarm is not None:
        disarm()  # a No outranks the arm (plan 1.5)
    return True


@router.post("/api/autostart/confirm", dependencies=[Depends(require_token)])
async def autostart_confirm_api(body: AutostartPromptRequest, request: Request) -> dict[str, Any]:
    """Explicit per-call consent tick for the open runtime auto-arm prompt.

    This is the only path that turns a detected meeting-app into an actually
    armed (recording) session -- detection alone never starts a call. The
    answer counts only for the valid prompt with this id; anything else is 409.
    """
    monitor = get_active_monitor()
    start = getattr(request.app.state, "start_from_prompt", None)
    if monitor is not None and start is not None:
        layer = _answered_layer(body)
        if layer not in {"notes", "notes_plus_assist"}:
            raise HTTPException(status_code=400, detail="Unknown layer")
        outcome = await answer_prompt_yes(start, body.prompt_id, layer)
        if outcome.layer is None:
            status = {"no_pending_prompt": 409, "busy": 409, "switching": 409}.get(outcome.reason or "", 403)
            raise HTTPException(status_code=status, detail=outcome.reason)
        return {"status": "ok", "layer": outcome.layer, "layer_refused": outcome.reason}
    # ADR-007 point 2: this route offers only the Live coach; an answer naming another layer starts nothing.
    named = body.layer is not None or body.mode is not None
    if monitor is not None and named and _answered_layer(body) != "notes_plus_assist":
        raise HTTPException(status_code=403, detail="layer_not_offered")
    if monitor is None or not monitor.confirm_consent(body.prompt_id):
        raise HTTPException(status_code=409, detail="No pending autostart consent prompt")
    return {"status": "ok"}


@router.post("/api/autostart/decline", dependencies=[Depends(require_token)])
async def autostart_decline_api(body: AutostartPromptRequest, request: Request) -> dict[str, str]:
    """Decline the open runtime auto-arm prompt; 409 when the id is not the valid open prompt."""
    if not answer_prompt_no(getattr(request.app.state, "disarm", None), body.prompt_id):
        raise HTTPException(status_code=409, detail="No pending autostart consent prompt")
    return {"status": "ok"}


@router.post("/api/phase", dependencies=[Depends(require_token)])
async def set_phase_api(body: PhaseRequest) -> dict[str, str]:
    if body.phase not in {"discovery", "pitch", "closing"}:
        raise HTTPException(status_code=400, detail="Invalid phase")
    await hub_core.broadcast("phase", {"type": "phase_change", "phase": body.phase})
    return {"status": "ok"}


class DetectionFeedbackRequest(BaseModel):
    detection_type: str
    predicted_category: str
    corrected_category: str | None = None


class HintFeedbackRequest(BaseModel):
    hint: str
    feedback: str  # "up" or "down"
    context_utterance: str = ""
    context_utterances: list[str] = []
    timestamp_ms: int | None = None
    session_id: str = ""
    phase: str | None = None

    @field_validator("feedback")
    @classmethod
    def _validate_feedback(cls, value: str) -> str:
        normalized = value.strip().lower()
        if normalized not in {"up", "down"}:
            raise ValueError("feedback must be 'up' or 'down'")
        return normalized


@router.post("/api/detection-feedback", dependencies=[Depends(require_token)])
async def detection_feedback_api(body: DetectionFeedbackRequest) -> dict[str, Any]:
    """Record a user correction on a pain-point or objection detection.

    The endpoint accepts the predicted (and optionally corrected) category but
    never a transcript or trigger phrase. When measurement opt-in is enabled the
    aggregated, PII-stripped signal is forwarded to the configured endpoint.
    """
    payload = record_detection_correction(
        detection_type=body.detection_type,
        predicted_category=body.predicted_category,
        corrected_category=body.corrected_category,
    )
    return {"status": "ok", "forwarded": payload is not None}


class AskInsightRequest(BaseModel):
    text: str
    ts: int | None = None

    @field_validator("text")
    @classmethod
    def _validate_text(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("text must not be empty")
        return stripped


@router.post("/api/insights/ask", dependencies=[Depends(require_token)])
async def insights_ask_api(body: AskInsightRequest) -> dict[str, Any]:
    """Forward a vraag-box question onto the `insights` channel.

    `InsightEngine` publishes to that same channel, which makes its outbound
    connection a subscriber too (every hub client is) -- so this broadcast is
    how the question reaches the engine's ask-listener. Gated the same way
    every other `insights` payload is: `hub_core._broadcast_to_channel` drops
    it silently when deep insights are not entitled, and there is no running
    `InsightEngine` to pick it up when the feature/flag is off.
    """
    await hub_core.broadcast("insights", {"type": "ask", "text": body.text, "ts": body.ts})
    return {"status": "ok"}


@router.post("/api/hint-feedback", dependencies=[Depends(require_token)])
async def hint_feedback_api(body: HintFeedbackRequest) -> dict[str, Any]:
    """Record a thumbs-up/down vote on a single coaching hint.

    The record is written to ``data/feedback/hints.ndjson`` and can be used as
    eval-set input for hint-quality, objection or near-miss analysis.
    """
    record = HintFeedbackRecord(
        hint=body.hint.strip(),
        feedback=body.feedback,
        context_utterance=body.context_utterance.strip(),
        context_utterances=[u.strip() for u in body.context_utterances if isinstance(u, str) and u.strip()],
        timestamp_ms=body.timestamp_ms,
        session_id=body.session_id.strip() or None,
        phase=body.phase,
        source="tester_dashboard",
    )
    path = append_hint_feedback(record)
    return {"status": "ok", "path": str(path)}


@router.post("/api/swap-speakers", dependencies=[Depends(require_token)])
async def swap_speakers_api() -> dict[str, str]:
    await hub_core.broadcast("config", {"type": "swap_speakers"})
    return {"status": "ok"}


#: A session id as it appears in a report file name: the orchestrator makes ``str(uuid.uuid4())``.
#: Letters, digits, ``-`` and ``_`` only, so no ``/``, no ``..`` and no glob character ever
#: reaches the file lookup.
_SESSION_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")


def _local_report_path(session_id: str) -> Path | None:
    """The newest local report file of ``session_id`` in the report folder, or ``None``.

    Only a regular file directly in the report folder counts: a symlink, a directory, or a
    path that resolves anywhere else is never served.
    """
    from oncue.modules.reports import generator

    reports_dir = generator.REPORTS_DIR.resolve()
    if not reports_dir.is_dir():
        return None
    # The timestamp prefix sorts the files of one session oldest first.
    name_re = re.compile(rf"\d{{4}}-\d\d-\d\dT\d\d-\d\d-\d\d_{re.escape(session_id)}_report\.json")
    for path in sorted(reports_dir.glob(f"*_{session_id}_report.json"), reverse=True):
        if not name_re.fullmatch(path.name) or path.is_symlink() or not path.is_file():
            continue
        if path.resolve().parent != reports_dir:
            continue
        return path
    return None


@router.get("/api/reports/{session_id}", dependencies=[Depends(require_token)])
async def get_report_api(session_id: str) -> Response:
    """The local report of ``session_id`` exactly as it is on disk.

    The bytes of the local copy, unchanged: redacted when ``REPORT_REDACT_PII`` was on when it
    was written. The dashboard reads the enriched report here after ``report_enriched``, which
    itself carries no report text. ``no-store`` keeps the report out of the browser cache.
    """
    if not _SESSION_ID_RE.fullmatch(session_id):
        raise HTTPException(status_code=400, detail="Invalid session id")
    path = await asyncio.to_thread(_local_report_path, session_id)
    if path is None:
        raise HTTPException(status_code=404, detail="Report not found")
    try:
        content = await asyncio.to_thread(path.read_bytes)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="Report not found") from None
    return Response(content=content, media_type="application/json", headers={"Cache-Control": "no-store"})


@router.post("/api/v1/license/request", response_model=LeadResponse)
async def request_license(body: LeadRequest, request: Request) -> LeadResponse:
    """Email capture — issue a free license key and record lead in leads.ndjson.

    Unauthenticated by design (it issues free keys), so it is rate-limited per
    IP and the email length is capped in ``LeadRequest`` before any storage.
    """
    client_ip = request.client.host if request.client else "unknown"
    if not check_lead_rate_limit(client_ip):
        raise HTTPException(status_code=429, detail="Too many requests")
    try:
        return await capture_lead(body)
    except LockHeldError as exc:
        _logger.error("Lead not stored: %s", exc)
        raise HTTPException(status_code=503, detail="Lead not stored, try again") from exc


@router.get("/api/v1/license/status")
async def license_status() -> dict[str, str]:
    """Return current license status (grace / valid / expired / missing)."""
    status, message = check_license_at_startup()
    return {"status": status.value, "message": message}


@router.get("/api/v1/license/features")
async def license_features() -> dict[str, Any]:
    """Return the active tier and the feature-IDs it unlocks (read-only).

    No secret or key material is exposed — only "what may this install do".
    The dashboard uses this to badge and disable Pro-only controls so a Free
    user sees the feature exists but cannot activate a non-entitled mode.
    """
    policy = get_feature_policy()
    tier = policy.current_tier()
    return {
        "tier": tier,
        "features": sorted(TIER_FEATURES.get(tier, FREE_FEATURES)),
        "all_features": sorted(FEATURE_IDS),
    }


def _terminate_self() -> None:
    """Start the same shutdown path an external SIGTERM takes."""
    os.kill(os.getpid(), _signal_module.SIGTERM)


@router.post("/api/shutdown", dependencies=[Depends(require_token)])
async def shutdown_server() -> dict[str, str]:
    """Graceful shutdown: broadcast server_shutdown to all WS clients, then SIGTERM."""
    _logger.warning("Shutdown request received via /api/shutdown")

    try:
        await hub_core.broadcast(
            "system",
            {"type": "server_shutdown", "reason": "manual_stop_from_dashboard"},
        )
    except Exception:
        pass

    async def _delayed_exit() -> None:
        await asyncio.sleep(0.5)
        os.kill(os.getpid(), _signal_module.SIGTERM)

    asyncio.create_task(_delayed_exit())
    return {"status": "shutdown_initiated"}
