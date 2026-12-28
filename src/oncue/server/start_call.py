"""The dashboard's Start Call on the one server: a coached recording (plan een-server, rows 3, 4 and 6).

No second start path: it arms the coach and starts through ``ServerRuntime.start_recording``,
or enables the layer on the running recording.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import HTTPException

from oncue.__main__ import _extract_consent, _parse_call_config
from oncue.core.config import build_module_configs
from oncue.core.context_docs import parse_client_slug_from_payload
from oncue.notetaker.settings_api import configured_mic
from oncue.server.coach import CoachController
from oncue.server.layer_policy import ASSIST_LAYER, Refused
from oncue.server.lifecycle import ServerRuntime
from oncue.websocket.hub_core import _resolve_llm_provider, live_transcription_backend

SETTINGS_LOCKED = "coach_settings_locked"


def _refused(reason: str, status: int = 403) -> HTTPException:
    return HTTPException(status_code=status, detail=reason)


def _ai_boundary(config: dict[str, Any]) -> tuple[Any, ...]:
    """Where a conversation's audio and text may go: the report of a running recording keeps the first answer."""
    return (
        config.get("privacy"),
        _resolve_llm_provider(config),
        parse_client_slug_from_payload(config),
        live_transcription_backend(config),
    )


async def start_coached_call(runtime: ServerRuntime, coach: CoachController, config: dict[str, Any]) -> dict[str, Any]:
    """``config`` is validated and entitled already. A refusal starts nothing."""
    async with coach.start_call_lock:  # a second Start Call sees what the first one did
        with runtime.state.lock:
            engine = runtime.state.recording.engine
        if coach.attached:
            if engine is None:  # the demo: a layer without a recording
                raise _refused("already_on", 409)
            return await _update(coach, engine, config)
        if engine is None:
            return await _start(runtime, coach, config)
        await _enable(coach, engine, config)
        return {"status": "ok"}


async def _start(runtime: ServerRuntime, coach: CoachController, config: dict[str, Any]) -> dict[str, Any]:
    armed = await coach.arm(config, replace=True)  # every layer check, before anything starts
    if isinstance(armed, Refused):
        raise _refused(armed.reason)
    # The system mix is the recorder's own default; only the phone tap is a choice of source.
    source = config.get("prospect_source")
    result = await runtime.start_recording(
        configured_mic(),
        consent=_extract_consent(config),
        prompt={"prospect_source": source} if source == "audiotee_call" else None,
    )
    if not result.ok:
        raise _refused(result.reason or result.status, 409)
    if not coach.attached:  # row 10: the recording runs without the coach, and says why
        return {"status": "ok", "coach_reason": runtime.state.coach.arm_reason or "attach_failed"}
    return {"status": "ok"}


async def _update(coach: CoachController, engine: Any, config: dict[str, Any]) -> dict[str, Any]:
    running = coach.config
    if running is None:
        raise _refused(SETTINGS_LOCKED, 409)
    if {**running, "consent": None} == {**config, "consent": None}:
        return {"status": "ok"}
    if _ai_boundary(running) != _ai_boundary(config):
        raise _refused(SETTINGS_LOCKED, 409)
    # The modules read their config when they start, so the layer is re-attached; the recording stays.
    await _enable(coach, engine, config, replace=True)
    return {"status": "ok"}


async def _enable(coach: CoachController, engine: Any, config: dict[str, Any], *, replace: bool = False) -> None:
    session_id = Path(engine.snapshot().directory).name
    call_config = _parse_call_config(config)
    checked = coach.check(session_id, config)  # before a detach, so a refusal keeps the old layer on
    if isinstance(checked, Refused):
        raise _refused(checked.reason)
    if replace:
        await coach.detach(off_reason="config_update")
    result = await coach.enable(
        call_config,
        build_module_configs(call_config),
        session_id=session_id,
        source="start_call",
        layer=ASSIST_LAYER,
        config=config,
        engine=engine,
        checked=checked,
    )
    if isinstance(result, Refused):
        raise _refused(result.reason, 409)
    await coach.publish_started(config)
