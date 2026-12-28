"""The settings window's routes: Recording tab values and What's new (included by ``build_router``)."""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import Callable

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from oncue.audio.capture import list_audio_devices
from oncue.core import calendar_context, calendar_ics_fetch, notetaker_settings
from oncue.core.config import calendar_context_enabled
from oncue.notetaker import i18n as nt_i18n
from oncue.notetaker.sessions import one_line_reason
from oncue.notetaker.transcription import keep_audio

logger = logging.getLogger("oncue.record_server")


def input_indices() -> set[int]:
    return {int(d["index"]) for d in list_audio_devices() if int(d.get("max_input_channels", 0) or 0) > 0}


def configured_mic() -> int | None:
    """The Recording tab's microphone; ``None`` (system default) when unset or no longer present."""
    from oncue.core.config import load_env

    load_env()
    if not (os.environ.get("MIC_INPUT_DEVICE") or "").strip():
        return None
    return notetaker_settings.configured_mic(input_indices())


def autostart_enabled() -> bool:
    """``NOTETAKER_AUTOSTART`` from the environment or ``.env``; a broken value stays off."""
    from oncue.core.config import NotetakerConfig, load_env

    load_env()
    try:
        return NotetakerConfig.from_env().autostart
    except ValueError as exc:
        logger.error("Invalid notetaker setting (%s); automatic start stays off", exc)
        return False


def build_settings_router(
    guard: Callable[[Request], None],
    changelog_path: Callable[[], object],
    restart_autostart: Callable[[], object] | None,
) -> APIRouter:
    router = APIRouter()

    @router.post("/api/settings/language")
    async def language_save(request: Request) -> JSONResponse:
        guard(request)
        try:
            body = await request.json()
            if not isinstance(body, dict) or set(body) not in ({"language"}, {"call_language"}):
                raise ValueError("invalid language request")
            spoken = "call_language" in body
            await asyncio.to_thread(notetaker_settings.apply_language, next(iter(body.values())), spoken=spoken)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=nt_i18n.msg("invalid_request")) from exc
        except OSError as exc:
            raise HTTPException(status_code=500, detail=nt_i18n.msg("settings_save_failed")) from exc
        return JSONResponse({"ok": True})

    @router.get("/api/settings/recording")
    def recording(request: Request) -> JSONResponse:
        guard(request)
        mic = configured_mic()
        return JSONResponse(
            {
                "mic": "" if mic is None else str(mic),
                "keep_audio": keep_audio(),
                "autostart": autostart_enabled(),
                "calendar_context": calendar_context_enabled(),
                "calendar_ics": {
                    "supported": calendar_ics_fetch.ics_supported(),
                    "present": bool((os.environ.get(calendar_ics_fetch.ENV_KEY) or "").strip()),
                },
            }
        )

    @router.post("/api/settings/recording")
    async def recording_save(request: Request) -> JSONResponse:
        """Validate every field first, then write; an unknown key or a bad value writes nothing."""
        guard(request)
        try:
            body = await request.json()
        except ValueError:
            body = None
        if not isinstance(body, dict):
            raise HTTPException(status_code=400, detail=nt_i18n.msg("invalid_request"))
        try:
            updates = notetaker_settings.validate_recording(body, input_indices())
        except notetaker_settings.SettingsError as exc:
            raise HTTPException(status_code=400, detail=nt_i18n.msg("settings_invalid", reason=str(exc))) from exc
        try:
            await asyncio.to_thread(notetaker_settings.apply_recording, updates)
        except OSError as exc:
            logger.error("Saving the recording settings failed: %s", one_line_reason(exc))
            raise HTTPException(status_code=500, detail=nt_i18n.msg("settings_save_failed")) from exc
        if body.get("calendar_context") is False:
            calendar_context.clear()
        if "calendar_ics_url" in body:  # removed or replaced: names from the old link must not live on
            calendar_context.clear_source("ics")
        if "autostart" in body and restart_autostart is not None:
            await restart_autostart()
        return JSONResponse({"ok": True})

    @router.get("/api/settings/whats-new")
    def whats_new(request: Request) -> JSONResponse:
        guard(request)
        from oncue import __version__

        try:
            text = notetaker_settings.whats_new(changelog_path(), __version__)
        except FileNotFoundError:
            raise HTTPException(status_code=404, detail=nt_i18n.msg("whats_new_unavailable")) from None
        except OSError as exc:
            logger.error("Reading CHANGELOG.md failed: %s", one_line_reason(exc))
            raise HTTPException(status_code=500, detail=nt_i18n.msg("whats_new_unavailable")) from exc
        if text is None:
            raise HTTPException(status_code=404, detail=nt_i18n.msg("whats_new_unavailable"))
        return JSONResponse({"version": __version__, "text": text})

    return router
