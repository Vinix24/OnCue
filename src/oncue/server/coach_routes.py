"""POST /api/coach/on and /api/coach/off: the only HTTP way to the Live coach layer.

The route exists next to the checks: it calls ``CoachController.enable``, which cannot attach
without ``LayerPolicy``. It sits behind the same localhost and origin guard as the notetaker's routes.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request

from oncue.__main__ import _parse_call_config
from oncue.core.config import build_module_configs
from oncue.core.privacy_gate import validate_privacy
from oncue.notetaker.api import guard_local
from oncue.server.coach import CoachController
from oncue.server.layer_policy import ASSIST_LAYER, LIVE_COACH_NOT_INSTALLED, Refused
from oncue.server.state import AppState
from oncue.websocket.hub_core import _apply_klant_config

_REFUSAL_DETAIL = {LIVE_COACH_NOT_INSTALLED: "Live coach is not installed"}
_REFUSAL_STATUS = {"already_on": 409, "no_recording": 409, "no_audio": 409, "recording_started": 409}


def build_coach_router(coach: CoachController, state: AppState, port: Callable[[], int]) -> APIRouter:
    router = APIRouter()

    @router.post("/api/coach/on")
    async def coach_on(request: Request) -> dict[str, Any]:
        guard_local(request, port())
        try:
            body = await request.json()
            config = body.get("config", body) if isinstance(body, dict) else None
            if not isinstance(config, dict):
                raise ValueError("config must be an object")
            # Same order as Start Call: validate the caller's profile, then the client's klant.yaml
            # sets the ceiling, before the config is parsed and the policy runs.
            if "privacy" in config:
                config["privacy"] = validate_privacy(config["privacy"])
                if config["privacy"] is None:
                    del config["privacy"]
            _apply_klant_config(config)
            call_config = _parse_call_config(config)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        # The recording is read once, after the body: the same one for policy, audit line and attach.
        with state.lock:
            engine = state.recording.engine
        if engine is None:
            armed = await coach.arm(config)  # row 1: nothing starts; the next recording attaches
            if isinstance(armed, Refused):
                raise HTTPException(
                    status_code=_REFUSAL_STATUS.get(armed.reason, 403),
                    detail=_REFUSAL_DETAIL.get(armed.reason, armed.reason),
                )
            return {"ok": True, "armed": True, "audio_warnings": {}}
        result = await coach.enable(
            call_config,
            build_module_configs(call_config),
            session_id=Path(engine.snapshot().directory).name,
            source="manual",
            layer=ASSIST_LAYER,
            config=config,
            engine=engine,
        )
        if isinstance(result, Refused):
            raise HTTPException(
                status_code=_REFUSAL_STATUS.get(result.reason, 403),
                detail=_REFUSAL_DETAIL.get(result.reason, result.reason),
            )
        return {"ok": True, "audio_warnings": result.missing}

    @router.post("/api/coach/off")
    async def coach_off(request: Request) -> dict[str, Any]:
        guard_local(request, port())
        was_armed = coach.disarm("manual_off")  # row 9
        return {"ok": True, "was_on": await coach.detach(off_reason="manual") or was_armed}

    return router
