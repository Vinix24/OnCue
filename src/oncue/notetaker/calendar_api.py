"""The calendar-context routes: the shell polls the switch and posts items."""

from __future__ import annotations

from collections.abc import Callable

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from oncue.core import calendar_context
from oncue.core.config import calendar_context_enabled
from oncue.notetaker import i18n as nt_i18n


def build_calendar_router(guard: Callable[[Request], None]) -> APIRouter:
    router = APIRouter()

    @router.get("/api/context/calendar")
    def calendar_state(request: Request) -> JSONResponse:
        guard(request)
        return JSONResponse({"enabled": calendar_context_enabled()})

    @router.post("/api/context/calendar")
    async def calendar_post(request: Request) -> JSONResponse:
        guard(request)
        if not calendar_context_enabled():
            raise HTTPException(status_code=409, detail=nt_i18n.msg("invalid_request"))
        try:
            body = await request.json()
            if not isinstance(body, dict) or set(body) != {"source", "items"} or body["source"] != "shell":
                raise ValueError("invalid body")
            items = calendar_context.parse_items(body["items"])
        except ValueError as exc:  # CalendarItemError, a body that is not JSON
            raise HTTPException(status_code=400, detail=nt_i18n.msg("invalid_request")) from exc
        if not calendar_context.set_items("shell", items):  # switched off while the body was read
            raise HTTPException(status_code=409, detail=nt_i18n.msg("invalid_request"))
        return JSONResponse({"ok": True})

    return router
