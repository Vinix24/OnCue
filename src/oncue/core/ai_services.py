"""Local register of AI services (``ai_services.json``), storage only (ADR-013).

Holds no key or secret. Validation errors name the field, never the submitted value.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import secrets
import tempfile
import threading
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlparse

from oncue.core.env_writer import _default_env_path
from oncue.core.outbound_policy import is_loopback_host, tier_of

SCHEMA_VERSION = 1
FILE_NAME = "ai_services.json"

#: Fields per kind, besides ``id``, ``label`` and ``kind``.
KIND_FIELDS: dict[str, tuple[str, ...]] = {
    "openrouter": ("model",),
    "ollama": ("model", "base_url"),
    "azure": ("model", "endpoint", "api_version"),
    "vertex": ("model", "project", "location"),
    "custom": ("model", "base_url"),
    "openai": ("model",),
    "groq": ("model",),
    "gemini": ("model",),
}
#: Kinds that only the migration may create; ``add_service`` refuses them.
MIGRATION_ONLY_KINDS = frozenset({"openai", "groq", "gemini"})
_URL_FIELDS = frozenset({"base_url", "endpoint"})
_MAX_LEN = 500
#: Ids end up in env names (``ONCUE_SERVICE_<ID>_KEY``): lower-case hex only, so no two collide.
_ID_RE = re.compile(r"svc_[0-9a-f]{16}")

# One process writes the register; every read-modify-write runs under this lock.
# Reentrant: ai_services_sync holds it across key, register and mirror.
_write_lock = threading.RLock()


class AIServicesError(Exception):
    """Base class of every error this module raises."""


class AIServicesValidationError(AIServicesError, ValueError):
    """A submitted value is invalid. The message names the field, never the value."""


class AIServicesNotFoundError(AIServicesError, LookupError):
    """No service with that id."""


class AIServicesFileError(AIServicesError):
    """The register file is unreadable, corrupt or of an unknown version. It is left untouched."""


def _path() -> Path:
    return _default_env_path().parent / FILE_NAME


def _check_text(name: str, value: Any) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > _MAX_LEN:
        raise AIServicesValidationError(f"invalid field: {name}")
    return value.strip()


def _check_url(name: str, value: Any) -> str:
    text = _check_text(name, value)
    try:
        parsed = urlparse(text)
        host = parsed.hostname
        _ = parsed.port  # a bad port raises ValueError
    except ValueError:
        raise AIServicesValidationError(f"invalid field: {name}") from None
    if parsed.scheme not in ("http", "https") or not host or "@" in parsed.netloc or parsed.query or parsed.fragment:
        raise AIServicesValidationError(f"invalid field: {name}")
    if parsed.scheme == "http" and not is_loopback_host(host):
        raise AIServicesValidationError(f"invalid field: {name} (https required)")
    return text


def _check_fields(kind: str, fields: Any, *, partial: bool) -> dict[str, str]:
    if not isinstance(fields, dict):
        raise AIServicesValidationError("invalid fields")
    allowed = set(KIND_FIELDS[kind]) | ({"label"} if partial else set())
    for name in fields:
        if name not in allowed:
            raise AIServicesValidationError(f"unexpected field: {name}")
    if not partial:
        for name in KIND_FIELDS[kind]:
            if name not in fields:
                raise AIServicesValidationError(f"missing field: {name}")
    return {n: (_check_url if n in _URL_FIELDS else _check_text)(n, v) for n, v in fields.items()}


def _check_stored(raw: Any) -> dict[str, str]:
    kind = raw.get("kind") if isinstance(raw, dict) else None
    try:
        if not isinstance(kind, str) or kind not in KIND_FIELDS:
            raise AIServicesValidationError("shape")
        if set(raw) != {"id", "label", "kind", *KIND_FIELDS[kind]}:
            raise AIServicesValidationError("shape")
        rest = {k: v for k, v in raw.items() if k not in ("id", "kind")}
        if not isinstance(raw["id"], str) or not _ID_RE.fullmatch(raw["id"]):
            raise AIServicesValidationError("id")
        return {"id": raw["id"], "kind": kind, **_check_fields(kind, rest, partial=True)}
    except AIServicesValidationError:
        raise AIServicesFileError("invalid service entry") from None


def _read() -> dict[str, Any]:
    path = _path()
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {"schema_version": SCHEMA_VERSION, "default": None, "services": []}
    except (OSError, UnicodeDecodeError) as exc:
        raise AIServicesFileError(f"cannot read {FILE_NAME}") from exc
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise AIServicesFileError(f"{FILE_NAME} is not valid JSON") from exc
    if not isinstance(data, dict) or set(data) != {"schema_version", "default", "services"}:
        raise AIServicesFileError(f"{FILE_NAME} has an unexpected shape")
    version = data["schema_version"]
    if isinstance(version, bool) or version != SCHEMA_VERSION:
        raise AIServicesFileError(f"{FILE_NAME} has an unsupported schema version")
    if not isinstance(data["services"], list):
        raise AIServicesFileError(f"{FILE_NAME} has an unexpected shape")
    services = [_check_stored(s) for s in data["services"]]
    ids = [s["id"] for s in services]
    if len(set(ids)) != len(ids) or (data["default"] is not None and data["default"] not in ids):
        raise AIServicesFileError(f"{FILE_NAME} has inconsistent ids")
    return {"schema_version": SCHEMA_VERSION, "default": data["default"], "services": services}


def _write(data: dict[str, Any]) -> None:
    path = _path()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{FILE_NAME}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=2, allow_nan=False)
            handle.flush()
            os.fsync(handle.fileno())
        if os.name == "posix":
            os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):  # vnx-silent-except: temp cleanup must not mask the write error
            os.unlink(tmp)
        raise


def load() -> dict[str, Any]:
    """Return the whole register; a missing file is an empty register."""
    return _read()


def list_services() -> list[dict[str, str]]:
    return load()["services"]


def get(service_id: str) -> dict[str, str] | None:
    return next((s for s in list_services() if s["id"] == service_id), None)


def _find(data: dict[str, Any], service_id: str) -> dict[str, str]:
    for service in data["services"]:
        if service["id"] == service_id:
            return service
    raise AIServicesNotFoundError("unknown service id")


def _new_service(data: dict[str, Any], kind: str, label: str, fields: dict[str, str]) -> str:
    """Validate and append a service to ``data`` (the caller holds the lock and writes); returns its id."""
    entry = {"label": _check_text("label", label), **_check_fields(kind, fields, partial=False)}
    taken = {s["id"] for s in data["services"]}
    service_id = "svc_" + secrets.token_hex(8)
    while service_id in taken:
        service_id = "svc_" + secrets.token_hex(8)
    data["services"].append({"id": service_id, "kind": kind, **entry})
    return service_id


def add_service(kind: str, label: str, fields: dict[str, str]) -> str:
    """Add a service and return its generated id. Never the default by itself."""
    if kind not in KIND_FIELDS or kind in MIGRATION_ONLY_KINDS:
        raise AIServicesValidationError("invalid field: kind")
    with _write_lock:
        data = _read()
        service_id = _new_service(data, kind, label, fields)
        _write(data)
    return service_id


def add_migrated_service(data: dict[str, Any], kind: str, label: str, fields: dict[str, str]) -> str:
    """Internal path for the migration from ``.env``: also creates the kinds ``add_service`` refuses."""
    if kind not in KIND_FIELDS:
        raise AIServicesValidationError("invalid field: kind")
    return _new_service(data, kind, label, fields)


def add_offered_service(data: dict[str, Any], kind: str, label: str, fields: dict[str, str]) -> str:
    """Add a service to ``data`` inside a caller's transaction; refuses the migration-only kinds."""
    if kind not in KIND_FIELDS or kind in MIGRATION_ONLY_KINDS:
        raise AIServicesValidationError("invalid field: kind")
    return _new_service(data, kind, label, fields)


def update_service(service_id: str, fields: dict[str, str]) -> None:
    """Change some fields (or the label) of a service; the kind never changes."""
    with _write_lock:
        data = _read()
        service = _find(data, service_id)
        service.update(_check_fields(service["kind"], fields, partial=True))
        _write(data)


def remove_service(service_id: str) -> None:
    """Remove a service. Removing the default leaves no default."""
    with _write_lock:
        data = _read()
        _find(data, service_id)
        data["services"] = [s for s in data["services"] if s["id"] != service_id]
        if data["default"] == service_id:
            data["default"] = None
        _write(data)


def set_default(service_id: str | None) -> None:
    with _write_lock:
        data = _read()
        if service_id is not None:
            _find(data, service_id)
        data["default"] = service_id
        _write(data)


def tier_of_service(service: dict[str, str]) -> Literal["local", "tenant", "public"]:
    """Derive the privacy tier from the stored fields; never stored, never taken from input."""
    kind = service.get("kind")
    if kind in ("ollama", "custom"):
        host = urlparse(service.get("base_url") or "").hostname
        return "local" if is_loopback_host(host) else "public"
    if kind in ("azure", "vertex"):
        return tier_of(kind)
    return "public"
