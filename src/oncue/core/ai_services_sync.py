"""Keys, one lock and the mirror for the AI services register (ADR-013, P2a2).

Keys live in ``.env`` as ``ONCUE_SERVICE_<ID>_KEY``. The default service is mirrored into the
existing ``.env`` names, so every path that still reads ``.env`` keeps working. Every change runs
under the register's lock in a fixed order (key, register, mirror; a removed key is deleted after the
register write instead); a failure repairs ``.env`` from the register as it stands on disk and then
raises. No function returns or logs a key.
"""

from __future__ import annotations

import logging
import os
import re
import threading
from collections.abc import Callable
from typing import Any

from dotenv import dotenv_values

from oncue.core import ai_services as reg
from oncue.core import env_writer
from oncue.core.env_writer import set_env_vars, unset_env_vars
from oncue.wizard.detectors import provider_key_env

logger = logging.getLogger(__name__)

KEEP: Any = object()  # "leave the key as it is", as opposed to None, which removes it
_ORPHAN_RE = re.compile(r"ONCUE_SERVICE_SVC_[0-9A-F]{16}_KEY")
#: Register field -> existing ``.env`` name, per kind (custom is never mirrored beyond provider and model).
ENV_FIELDS: dict[str, dict[str, str]] = {
    "ollama": {"base_url": "OLLAMA_BASE_URL"},
    "azure": {"endpoint": "AZURE_OPENAI_ENDPOINT", "api_version": "AZURE_OPENAI_API_VERSION"},
    "vertex": {"project": "GCP_PROJECT", "location": "GCP_LOCATION"},
}


def key_var(service_id: str) -> str:
    """The ``.env`` name of a service's key; refuses anything but a register id."""
    if not reg._ID_RE.fullmatch(service_id):
        raise reg.AIServicesValidationError("invalid service id")
    return f"ONCUE_SERVICE_{service_id.upper()}_KEY"


def key_present(service_id: str) -> bool:
    return bool(_file_values().get(key_var(service_id)))


def service_key(service_id: str) -> str | None:
    """A service's key (``.env``, then the process) for building its client only; ``None`` when unset."""
    name = key_var(service_id)
    return (_file_values().get(name) or os.environ.get(name) or "").strip() or None


def _file_values() -> dict[str, str | None]:
    path = env_writer._default_env_path()
    return dict(dotenv_values(path)) if path.exists() else {}


def _env(updates: dict[str, str | None]) -> None:
    """Write to ``.env`` (None removes) and mirror it into the running process."""
    if updates and all(v is None for v in updates.values()):
        unset_env_vars(list(updates))
    elif updates:
        set_env_vars(updates)
    for name, value in updates.items():
        if value is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = value


def _key_names(kind: str) -> list[str]:
    name = provider_key_env(kind)
    if name is None:
        return []
    # build_client reads GOOGLE_API_KEY before GEMINI_API_KEY (also from the process): keep both in step.
    return [name, "GOOGLE_API_KEY"] if kind == "gemini" else [name]


def _mirror(data: dict[str, Any], gone: dict[str, str] | None = None) -> list[str]:
    """Write the default service to the existing names; ``gone`` is a removed default whose key is removed.

    Returns the names whose value in ``.env`` differed (names only, never values).
    """
    default = next((s for s in data["services"] if s["id"] == data["default"]), None)
    want: dict[str, str | None] = {"LLM_PROVIDER": "none"}
    if default is None and gone is not None:
        want.update({name: None for name in _key_names(gone["kind"])})
    if default is not None:
        want = {"LLM_PROVIDER": default["kind"], "LLM_MODEL": default["model"]}
        if default["kind"] != "custom":
            want.update({name: default[f] for f, name in ENV_FIELDS.get(default["kind"], {}).items()})
            value = _file_values().get(key_var(default["id"])) or None
            want.update({name: value for name in _key_names(default["kind"])})
    current = _file_values()
    changed = {n: v for n, v in want.items() if (current.get(n) or None) != v}
    if changed:
        _env(changed)
    for name, value in want.items():  # the running process follows the file even when the file is right
        if value is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = value
    return sorted(changed)


def _drop_orphans(data: dict[str, Any]) -> None:
    known = {key_var(s["id"]) for s in data["services"]}
    orphans = sorted(n for n in _file_values() if _ORPHAN_RE.fullmatch(n) and n not in known)
    if orphans:
        _env({n: None for n in orphans})
        logger.warning("AI services: removed orphan key %s", ", ".join(orphans))


def _heal(var: str | None, snapshot: str | None, committed: bool, gone: dict[str, str] | None = None) -> None:
    """Called under the lock after a failed change: bring ``.env`` back in line with the register on disk."""
    try:
        if var is not None and not committed:
            _env({var: snapshot})
        if not reg._path().exists():  # an absent register is not an empty one: leave the mirror and orphans alone
            return
        data = reg._read()
        _drop_orphans(data)
        _mirror(data, gone if data["default"] is None else None)
    except Exception:  # vnx-silent-except: the original error is raised by the caller; this only logs the failed repair
        logger.error("AI services: could not restore .env from the register", exc_info=False)


def transact(change: Callable[[dict[str, Any]], str], key: str | None = KEEP) -> str:
    """Apply ``change`` (in memory, returns the service id), then key, register and mirror, under one lock.

    ``key`` is the new key (``None`` removes it, ``KEEP`` leaves it). A new key is written before the
    register, a removed key is deleted after it. Any failure restores ``.env`` from
    the register and re-raises the original error.
    """
    with reg._write_lock:
        data = reg._read()
        previous = next((s for s in data["services"] if s["id"] == data["default"]), None)
        service_id = change(data)
        var = key_var(service_id) if key is not KEEP else None
        snapshot = _file_values().get(var) if var else None
        gone = previous if data["default"] is None else None
        committed = False
        try:
            if var and key is not None:  # a new key goes in before the register ...
                _env({var: key})
            reg._write(data)
            committed = True
            if var and key is None:  # ... a removed key is deleted after it (a kill leaves only an orphan key)
                _env({var: None})
            _mirror(data, gone)
        except BaseException:
            _heal(var, snapshot, committed, gone)
            raise
        return service_id


def remove(service_id: str) -> None:
    def change(data: dict[str, Any]) -> str:
        reg._find(data, service_id)
        data["services"] = [s for s in data["services"] if s["id"] != service_id]
        data["default"] = None if data["default"] == service_id else data["default"]
        return service_id

    transact(change, key=None)


def set_default(service_id: str | None) -> None:
    def change(data: dict[str, Any]) -> str:
        if service_id is not None:
            reg._find(data, service_id)
        data["default"] = service_id
        return service_id or ""

    transact(change)


#: Display name per kind, used as the label of a migrated service.
_KIND_LABELS = {
    "openrouter": "OpenRouter", "ollama": "Ollama", "azure": "Azure OpenAI", "vertex": "Vertex AI",
    "openai": "OpenAI", "groq": "Groq", "gemini": "Gemini",
}  # fmt: skip
#: Defaults ``build_client`` applies when the name is empty.
_FIELD_DEFAULTS = {"base_url": "http://localhost:11434/v1", "api_version": "2024-10-21", "location": "europe-west4"}
_started = False
_start_lock = threading.Lock()


def _setting(name: str) -> str:
    return (_file_values().get(name) or os.environ.get(name) or "").strip()


def _yaml_model(kind: str) -> str:
    from oncue.core.config import load_yaml
    from oncue.core.paths import resolve_app_resource

    entry = (load_yaml(resolve_app_resource("config/llm_models.yaml")).get("providers") or {}).get(kind)
    models = entry.get("models") if isinstance(entry, dict) else None
    return next((m for m in models if isinstance(m, str) and m.strip()), "") if isinstance(models, list) else ""


def _refuse(name: str) -> bool:
    logger.warning("AI services: no register created, check %s in .env", name)
    return False


def migrate_from_env() -> bool:
    """Build the register once from ``.env`` when it does not exist; True when it was created.

    A setting the register refuses leaves no register and ``.env`` untouched (the next start retries).
    """
    with reg._write_lock:
        if reg._path().exists():
            return False
        kind = _setting("LLM_PROVIDER").lower()
        if kind in ("", "none"):
            reg._write({"schema_version": reg.SCHEMA_VERSION, "default": None, "services": []})
            return True
        if kind not in _KIND_LABELS:
            return _refuse("LLM_PROVIDER")
        model = _setting("LLM_MODEL") or _yaml_model(kind)
        if not model:
            return _refuse("LLM_MODEL")
        fields = {"model": model}
        names = {"model": "LLM_MODEL"}
        for field, name in ENV_FIELDS.get(kind, {}).items():
            fields[field] = _setting(name) or _FIELD_DEFAULTS.get(field, "")
            names[field] = name
        for field, value in fields.items():
            try:
                reg._check_fields(kind, {field: value}, partial=True)
            except reg.AIServicesValidationError:
                return _refuse(names[field])
        key_name = provider_key_env(kind)
        if kind == "gemini" and _setting("GOOGLE_API_KEY"):  # the order build_client uses
            key_name = "GOOGLE_API_KEY"
        key = _setting(key_name) if key_name else ""

        def change(data: dict[str, Any]) -> str:
            service_id = reg.add_migrated_service(data, kind, _KIND_LABELS[kind], fields)
            data["default"] = service_id
            return service_id

        transact(change, key or KEEP)
        return True


def repair() -> list[str]:
    """Remove orphan keys and rewrite a mirror that differs from the default; no register, no action."""
    with reg._write_lock:
        if not reg._path().exists():
            return []
        data = reg._read()
        _drop_orphans(data)
        fixed = _mirror(data)
        if fixed:
            logger.warning("AI services: repaired .env names %s", ", ".join(fixed))
        return fixed


def start_once() -> None:
    """Migration plus repair, once per process; a failure of either step is logged and never raised."""
    global _started
    with _start_lock:
        if _started:
            return
        _started = True
    for step in (migrate_from_env, repair):
        try:
            step()
        except Exception as exc:  # vnx-silent-except: a failing step must never stop the server from starting
            logger.error("AI services: %s failed (%s)", step.__name__, type(exc).__name__)
