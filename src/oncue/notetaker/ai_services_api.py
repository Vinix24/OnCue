"""Routes to list, remove and choose AI services (ADR-013, P2c1; included by ``build_router``).

Every write goes through ``ai_services_sync``. A response never holds a key, a key variable name or
submitted input: an error is a fixed reason code plus a catalogue message.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from oncue.core import ai_services as reg
from oncue.core import ai_services_sync as sync
from oncue.notetaker import i18n as nt_i18n

logger = logging.getLogger("oncue.record_server")

#: Kinds that can be added, and whether their key is required, optional or not used.
KEY_MODE = {"openrouter": "required", "ollama": "optional", "azure": "required", "vertex": "none", "custom": "optional"}
#: reason -> (status, message key)
_REASONS = {
    "invalid_request": (400, "invalid_request"), "unknown_service": (404, "unknown_service"),
    "register_unavailable": (409, "register_unavailable"), "save_failed": (500, "save_failed"),
    "invalid_field": (400, "invalid_field"),
}  # fmt: skip


class _RefusedError(Exception):
    def __init__(self, reason: str, field: str | None = None) -> None:
        self.reason = reason
        self.field = field  # only ever one of the kind's own field names


def _error(reason: str, field: str | None = None) -> JSONResponse:
    status, key = _REASONS[reason]
    params = {"field": field} if field else {}
    body: dict[str, Any] = {"ok": False, "reason": reason, "message": nt_i18n.msg(f"ai_{key}", **params)}
    return JSONResponse(body, status_code=status)


def _known(service_id: str) -> dict[str, str]:
    service = reg.get(service_id) if reg._ID_RE.fullmatch(service_id) else None
    if service is None:
        raise _RefusedError("unknown_service")
    return service


async def _run(work: Callable[[], dict[str, Any]]) -> JSONResponse:
    def guarded() -> dict[str, Any]:
        if not reg._path().exists():  # a missing register is never created from here
            raise reg.AIServicesFileError("no register")
        return work()

    try:
        return JSONResponse(await asyncio.to_thread(guarded))
    except _RefusedError as exc:
        return _error(exc.reason, exc.field)
    except reg.AIServicesValidationError:  # fixed reason: the register's message can name request keys
        return _error("invalid_request")
    except reg.AIServicesNotFoundError:
        return _error("unknown_service")
    except reg.AIServicesFileError as exc:
        logger.error("AI services API: register_unavailable (%s)", type(exc).__name__)
        return _error("register_unavailable")
    except OSError as exc:
        logger.error("AI services API: save_failed (%s)", type(exc).__name__)
        return _error("save_failed")


async def _body(request: Request, keys: set[str], optional: frozenset[str] = frozenset()) -> dict[str, Any]:
    try:
        body = await request.json()
    except ValueError:
        body = None
    if not isinstance(body, dict) or not keys <= set(body) or not set(body) <= keys | optional:
        raise _RefusedError("invalid_request")
    return body


def _check_key(key: Any, mode: str) -> str | None:
    """The key to store (``None`` = none), or a refusal. ``mode`` is the kind's ``KEY_MODE``."""
    from oncue.websocket.hub_wizard import _MIN_PROVIDER_KEY_LEN

    if key is None:
        if mode == "required":
            raise _RefusedError("invalid_request")
        return None
    text = key.strip() if isinstance(key, str) else ""
    if mode == "none" or len(text) < _MIN_PROVIDER_KEY_LEN or not text.isprintable():
        raise _RefusedError("invalid_request")
    return text


def _check_new(kind: Any, label: Any, fields: Any) -> None:
    """Refuse a bad request before any lock or file: names only the kind's own fields."""
    if not isinstance(kind, str) or kind not in KEY_MODE or not isinstance(fields, dict):
        raise _RefusedError("invalid_request")
    own = reg.KIND_FIELDS[kind]
    if not set(fields) <= set(own):  # an unknown key is never named
        raise _RefusedError("invalid_request")
    for name in own:
        try:
            reg._check_fields(kind, {name: fields[name]} if name in fields else {}, partial=name in fields)
        except reg.AIServicesValidationError:
            raise _RefusedError("invalid_field", name) from None
    try:
        reg._check_text("label", label)
    except reg.AIServicesValidationError:
        raise _RefusedError("invalid_request") from None


def build_ai_services_router(guard: Callable[[Request], None]) -> APIRouter:
    router = APIRouter()

    @router.get("/api/settings/ai-services")
    async def list_services(request: Request) -> JSONResponse:
        guard(request)

        def work() -> dict[str, Any]:
            data = reg.load()
            services = [
                {**s, "tier": reg.tier_of_service(s), "key_present": sync.key_present(s["id"])}
                for s in data["services"]
            ]
            kinds = [{"kind": k, "fields": list(reg.KIND_FIELDS[k]), "key": m} for k, m in KEY_MODE.items()]
            return {"default": data["default"], "services": services, "kinds": kinds}

        return await _run(work)

    @router.post("/api/settings/ai-services")
    async def add_service(request: Request) -> JSONResponse:
        guard(request)
        try:
            body = await _body(request, {"kind", "label", "fields"}, frozenset({"key"}))
            kind, label, fields = body["kind"], body["label"], body["fields"]
            _check_new(kind, label, fields)
            key = _check_key(body.get("key"), KEY_MODE[kind])
        except _RefusedError as exc:
            return _error(exc.reason, exc.field)

        def work() -> dict[str, Any]:
            def change(data: dict[str, Any]) -> str:
                return reg.add_offered_service(data, kind, label, fields)

            return {"ok": True, "id": sync.transact(change, sync.KEEP if key is None else key)}

        return await _run(work)

    @router.post("/api/settings/ai-services/{service_id}/key")
    async def set_key(service_id: str, request: Request) -> JSONResponse:
        guard(request)
        try:
            key = (await _body(request, {"key"}))["key"]
            if key is not None and not isinstance(key, str):
                raise _RefusedError("invalid_request")
        except _RefusedError as exc:
            return _error(exc.reason)

        def work() -> dict[str, Any]:
            stored = _check_key(key, KEY_MODE.get(_known(service_id)["kind"], "required"))

            def change(data: dict[str, Any]) -> str:
                return reg._find(data, service_id)["id"]  # removed since the check: not found

            sync.transact(change, stored)
            return {"ok": True}

        return await _run(work)

    @router.post("/api/settings/ai-services/default")
    async def set_default(request: Request) -> JSONResponse:
        guard(request)
        try:
            service_id = (await _body(request, {"id"}))["id"]
            if service_id is not None and not isinstance(service_id, str):
                raise _RefusedError("invalid_request")
        except _RefusedError as exc:
            return _error(exc.reason)

        def work() -> dict[str, Any]:
            if service_id is not None:
                _known(service_id)
            sync.set_default(service_id)
            return {"ok": True}

        return await _run(work)

    @router.delete("/api/settings/ai-services/{service_id}")
    async def remove_service(service_id: str, request: Request) -> JSONResponse:
        guard(request)

        def work() -> dict[str, Any]:
            _known(service_id)
            sync.remove(service_id)
            return {"ok": True}

        return await _run(work)

    return router
