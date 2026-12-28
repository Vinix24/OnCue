"""The first-start wizard's HTTP routes as a router built from injected dependencies.

``build_first_start_router(deps)`` returns a fresh ``APIRouter``; each handler reads
what it needs from the ``FirstStartDeps`` it was built with, never from a module
global. The runner mounts the router on its own app next to the notetaker router.
"""

from __future__ import annotations

import asyncio
import datetime as _dt
import logging
import subprocess
import sys
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from oncue.core import first_start, i18n
from oncue.notetaker import api as nt_api
from oncue.notetaker import i18n as nt_i18n
from oncue.notetaker.sessions import one_line_reason

logger = logging.getLogger("oncue.record_server")

VOICE_SAMPLE_NAME = "first-start-voice.wav"
VOICE_SILENT_DB = -50.0
VOICE_TEST_SECONDS = 5.0
# How long a skip waits for a running recording or transcription before it reports failure.
VOICE_DISCARD_WAIT_SECONDS = VOICE_TEST_SECONDS + 3.0
# Fixed System Settings panes; the endpoint accepts only these names, never a URL from the page.
SETTINGS_PANES = {
    "microphone": "x-apple.systempreferences:com.apple.preference.security?Privacy_Microphone",
    "system_audio": "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture",
}


@dataclass(frozen=True)
class FirstStartDeps:
    """What the routes need from the runner. Callables are read at request time.

    ``voice`` and ``voice_lock`` hold the one recorded sample at a time: the WAV is
    removed as soon as it has been transcribed (or has failed), so no user audio lingers.
    """

    state_path: Callable[[], Path]
    port: Callable[[], int]
    audit_writer: Callable[[], Any]
    record_mic_sample: Callable[[Path, asyncio.AbstractEventLoop], dict]
    tap_probe: Callable[[], dict]
    model_state: Callable[[], str]
    transcribe_sample: Callable[[Path], str]
    voice: dict
    voice_lock: threading.Lock


def voice_sample_path(state_path: Path) -> Path:
    return state_path.parent / VOICE_SAMPLE_NAME


def discard_voice_sample(path: Path) -> None:
    """Delete one voice sample; a failed delete is logged, never raised.

    Used on every failure path of the voice test and after transcription: the
    sample is test audio, not a recording, so no copy is kept anywhere.
    """
    try:
        path.unlink(missing_ok=True)
    except OSError as exc:
        logger.warning("Could not remove the first-start voice sample %s: %s", path, exc)


def _text(key: str, **params: object) -> str:
    """A first-start page message from the i18n catalog."""
    return i18n.t(f"first_start.{key}", lang=nt_i18n.language(), **params)


def _payload(state: first_start.FirstStartState) -> dict:
    return {
        "complete": first_start.is_complete(state),
        "privacy_accepted": state.privacy_accepted,
        "privacy_version": state.privacy_version,
        "privacy_version_expected": first_start.PRIVACY_VERSION,
        "completed_at": state.completed_at,
    }


async def _json_body(request: Request) -> dict:
    try:
        body = await request.json()
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}


def build_first_start_router(deps: FirstStartDeps) -> APIRouter:
    router = APIRouter()

    def guard(request: Request) -> None:
        nt_api.guard_local(request, deps.port())

    def read_state() -> first_start.FirstStartState:
        return first_start.read_state(deps.state_path())

    def audit(event_type: str, **extra: object) -> None:
        """One first-start audit line through the notetaker's own audit writer.

        Contains no personal data -- only the event, its time and (for an
        acceptance) the privacy version. A failed write refuses the step: the
        callers only touch the state file after this returns, so recording cannot
        be enabled without a decision record. The cause is logged; the page gets
        one plain sentence.
        """
        try:
            deps.audit_writer().write({"ts": _dt.datetime.now(_dt.UTC).isoformat(), "event_type": event_type, **extra})
        except Exception as exc:  # vnx-silent-except: turned into the page's own sentence
            logger.error("First-start audit write failed; %s not stored: %s", event_type, exc)
            raise HTTPException(status_code=500, detail=_text("save_step_failed")) from exc

    async def store(action) -> first_start.FirstStartState:
        try:
            return await asyncio.to_thread(action, deps.state_path())
        except first_start.PrivacyNotAcceptedError as exc:
            raise HTTPException(status_code=409, detail=nt_i18n.msg("first_start_privacy_required")) from exc
        except OSError as exc:
            logger.error("Could not store the first-start state: %s", exc)
            raise HTTPException(status_code=500, detail=nt_i18n.msg("first_start_save_failed")) from exc

    def clear_voice_sample() -> None:
        """Forget and delete the recorded sample (the user's voice, so not kept)."""
        with deps.voice_lock:
            path = deps.voice["path"]
            deps.voice.update({"path": None, "peak_db": None, "mean_db": None})
        if path:
            discard_voice_sample(Path(path))

    @router.get("/api/first-start")
    def api_first_start(request: Request) -> JSONResponse:
        guard(request)
        return JSONResponse(_payload(read_state()))

    @router.post("/api/first-start/privacy")
    async def api_first_start_privacy(request: Request) -> JSONResponse:
        guard(request)
        # The acceptance is what enables recording, so it is an audit decision.
        # Written before the state file, through the notetaker's own writer; a
        # failed write leaves the state untouched and returns an error.
        audit("first_start_privacy_accepted", privacy_version=first_start.PRIVACY_VERSION)
        return JSONResponse(_payload(await store(first_start.accept_privacy)))

    @router.post("/api/first-start/complete")
    async def api_first_start_complete(request: Request) -> JSONResponse:
        guard(request)
        # Completion also flips the recording gate, so audit it too -- but only
        # when the privacy acceptance that mark_completed requires is already
        # there; a refused completion is not a completed setup.
        if read_state().privacy_accepted:
            audit("first_start_completed")
        return JSONResponse(_payload(await store(first_start.mark_completed)))

    @router.post("/api/first-start/restart")
    async def api_first_start_restart(request: Request) -> JSONResponse:
        """Record that the user runs the setup again; the state itself is kept."""
        guard(request)
        audit("first_start_restarted")
        return JSONResponse(_payload(read_state()))

    @router.post("/api/first-start/preflight")
    async def api_first_start_preflight(request: Request) -> JSONResponse:
        """The silent page-load checks; a failure is reported, never raised.

        Only checks that cannot show a macOS permission prompt belong here (the
        speech model and the speed test). The route/tap check raises the system-audio
        prompt, so it runs on the voice card, not under the page load.
        """
        guard(request)

        def _check(detector) -> dict:
            try:
                result = detector()
            except Exception as exc:  # vnx-silent-except: reported to the page as a failed check
                logger.warning("First-start preflight check failed: %s", one_line_reason(exc))
                return {"ok": False, "error": "check_failed"}
            return {"ok": result.ok, "error": result.details.get("error")}

        def _run() -> dict:
            from oncue.wizard import detectors

            return {"speed": _check(detectors.detect_speed), "model": _check(detectors.detect_model)}

        return JSONResponse(await asyncio.to_thread(_run))

    @router.get("/api/permissions/system-audio/output")
    def api_system_audio_output(request: Request) -> dict:
        guard(request)
        from oncue.wizard.detectors import output_muted

        return {"muted": output_muted()}

    @router.post("/api/permissions/system-audio/probe")
    def api_system_audio_probe(request: Request) -> dict:
        guard(request)
        from oncue.wizard.detectors import probe_system_audio

        state = request.app.state.runtime.state
        with deps.voice_lock, state.lock:
            rec = state.recording
            if rec.probing:
                return {"status": "busy"}
            if deps.voice["recording"] or rec.engine is not None or rec.starting or rec.stopping:
                return {"status": "deferred"}
            deps.voice["probing"] = rec.probing = True
        try:
            return probe_system_audio()
        finally:
            with deps.voice_lock, state.lock:
                deps.voice["probing"] = rec.probing = False

    @router.post("/api/first-start/voice-test/record")
    async def api_first_start_voice_record(request: Request) -> JSONResponse:
        """Record about five seconds and run the call-audio tap, so both prompts come at once."""
        guard(request)
        voice, lock = deps.voice, deps.voice_lock
        with lock:
            if voice["recording"] or voice.get("probing"):
                raise HTTPException(status_code=409, detail=nt_i18n.msg("first_start_busy"))
            voice["recording"] = True
            previous = voice["path"]
            voice.update({"path": None, "peak_db": None, "mean_db": None, "discard": False})
        if previous:
            try:
                Path(previous).unlink(missing_ok=True)
            except OSError as exc:
                logger.warning("Could not remove the previous voice sample %s: %s", previous, exc)

        path, loop = voice_sample_path(deps.state_path()), asyncio.get_running_loop()
        tap_task = asyncio.create_task(asyncio.to_thread(deps.tap_probe))
        try:
            try:
                levels = await asyncio.to_thread(deps.record_mic_sample, path, loop)
            except Exception as exc:  # vnx-silent-except: shown as a fix card, never a stack trace
                discard_voice_sample(path)
                logger.warning("First-start voice test could not record: %s", one_line_reason(exc))
                return JSONResponse(
                    content={"status": "failed", "reason": _classify_mic_error(exc), "settings": "microphone"}
                )
            except BaseException:
                # Cancelled (client gone) or interrupted mid-recording: no sample may
                # stay behind even though no fix card can be shown.
                discard_voice_sample(path)
                raise
            try:
                tap = await tap_task
            except Exception as exc:  # vnx-silent-except: a failed probe is a fix card
                logger.warning("First-start system-audio probe failed: %s", one_line_reason(exc))
                tap = {"status": "failed", "settings": "system_audio"}
            peak = float(levels["peak_db"])
            reason = None
            if peak < VOICE_SILENT_DB:
                reason = {
                    "status": "failed",
                    "reason": "mic_silent",
                    "settings": "microphone" if sys.platform == "darwin" else None,
                }
            elif tap.get("status") == "failed":
                reason = {"status": "failed", "reason": "tap_failed", "settings": "system_audio"}
            if reason is not None:
                discard_voice_sample(path)
                return JSONResponse(content=reason)
            with lock:
                voice.update({"path": str(path), "peak_db": peak, "mean_db": float(levels["mean_db"])})
            return JSONResponse(
                content={
                    "status": "recorded",
                    "peak_db": round(peak, 1),
                    "mean_db": round(float(levels["mean_db"]), 1),
                    "tap": tap.get("status", "ok"),
                }
            )
        finally:
            try:
                await tap_task
            except Exception as exc:  # vnx-silent-except: already reported above
                logger.info("First-start system-audio probe ended with: %s", one_line_reason(exc))
            with lock:
                voice["recording"] = False
                if voice.get("discard"):  # skipped while this recording ran
                    voice.update({"path": None, "peak_db": None, "mean_db": None})
                    discard_voice_sample(path)

    @router.post("/api/first-start/voice-test/discard")
    async def api_first_start_voice_discard(request: Request) -> JSONResponse:
        """The user skipped the voice test: no sample may stay on disk."""
        guard(request)
        voice = deps.voice
        path = voice_sample_path(deps.state_path())
        loop = asyncio.get_running_loop()
        deadline = loop.time() + VOICE_DISCARD_WAIT_SECONDS
        # ok only after this route has seen the file gone: wait out a recording or transcription.
        while True:
            with deps.voice_lock:
                if not voice["recording"]:
                    voice.update({"path": None, "peak_db": None, "mean_db": None})
                    discard_voice_sample(path)
                    if path.exists():
                        raise HTTPException(status_code=500, detail=_text("save_step_failed"))
                    return JSONResponse({"ok": True})
                voice["discard"] = True  # a recording that outlasts the wait still deletes
            if loop.time() >= deadline:
                raise HTTPException(status_code=500, detail=_text("save_step_failed"))
            await asyncio.sleep(0.1)

    @router.post("/api/first-start/voice-test/transcribe")
    async def api_first_start_voice_transcribe(request: Request) -> JSONResponse:
        """Transcribe the stored sample; while the model downloads this returns at once."""
        guard(request)
        voice, lock = deps.voice, deps.voice_lock
        model_state = deps.model_state()
        if model_state == "downloading":
            return JSONResponse(content={"status": "model_downloading"})
        with lock:
            if voice["recording"]:
                raise HTTPException(status_code=409, detail=nt_i18n.msg("first_start_busy"))
            path = voice["path"]
        if not path or not Path(path).is_file():
            return JSONResponse(content={"status": "no_sample"})
        if model_state == "failed":
            clear_voice_sample()
            return JSONResponse(content={"status": "failed", "reason": "model_failed"})

        with lock:
            if voice["recording"]:
                raise HTTPException(status_code=409, detail=nt_i18n.msg("first_start_busy"))
            voice["recording"] = True
        try:
            try:
                words = await asyncio.to_thread(deps.transcribe_sample, Path(path))
            except Exception as exc:  # vnx-silent-except: a fix card, never a stack trace
                logger.warning("First-start voice transcription failed: %s", one_line_reason(exc))
                return JSONResponse(content={"status": "failed", "reason": "transcribe_failed"})
            if not words:
                return JSONResponse(content={"status": "empty"})
            return JSONResponse(content={"status": "ok", "transcript": words})
        finally:
            with lock:
                voice["recording"] = False
            clear_voice_sample()

    @router.post("/api/first-start/open-settings")
    async def api_first_start_open_settings(request: Request) -> JSONResponse:
        """Open one fixed macOS privacy pane; the page names it, never passes a URL."""
        guard(request)
        body = await _json_body(request)
        pane = str(body.get("pane", "")).strip()
        url = SETTINGS_PANES.get(pane)
        if url is None:
            raise HTTPException(status_code=400, detail=nt_i18n.msg("first_start_invalid_pane"))
        if sys.platform != "darwin":
            raise HTTPException(status_code=404, detail=nt_i18n.msg("first_start_settings_macos_only"))
        try:
            await asyncio.to_thread(subprocess.run, ["open", url], check=True, capture_output=True, timeout=10)
        except (OSError, subprocess.SubprocessError) as exc:
            logger.error("Opening System Settings pane %s failed: %s", pane, one_line_reason(exc))
            raise HTTPException(status_code=500, detail=nt_i18n.msg("first_start_settings_failed")) from exc
        return JSONResponse({"ok": True, "pane": pane})

    @router.get("/api/first-start/provider-options")
    async def api_first_start_provider_options(request: Request) -> JSONResponse:
        guard(request)
        from oncue.websocket import hub_wizard

        return JSONResponse(hub_wizard.provider_options())

    @router.post("/api/first-start/provider")
    async def api_first_start_provider(request: Request) -> JSONResponse:
        """Save the chosen AI service and key through the Live coach wizard's own writer."""
        guard(request)
        body = await _json_body(request)
        provider = str(body.get("provider", "")).strip().lower() or None
        from oncue.websocket import hub_wizard

        result = await hub_wizard.save_provider_key(str(body.get("key", "")), provider=provider)
        status = int(result.pop("status", 200))
        reason = str(result.get("reason") or "save_failed")
        known = {"saved", "no_key_needed", "key_required", "key_too_short", "provider_not_set", "unknown_provider"}
        return JSONResponse(
            status_code=status,
            content={
                "ok": bool(result.get("ok")),
                "reason": reason,
                "message": _text(reason if reason in known else "save_failed"),
                "provider": result.get("provider"),
                "model": result.get("model"),
            },
        )

    return router


def _classify_mic_error(exc: BaseException) -> str:
    text = str(exc).lower()
    denied = ("permission", "denied", "not allowed", "not authorized", "access")
    return "mic_denied" if any(word in text for word in denied) else "mic_failed"
