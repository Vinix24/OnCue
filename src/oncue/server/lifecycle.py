"""What the one server does around its routes: start gates, state message, recovery and shutdown.

``ServerRuntime`` holds the notetaker's runner glue for the one app (the script keeps its own copy
until it is removed). The lifespan starts the Live coach services and recovers sessions once;
the one app writes no run file, because there is no other route to find it.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import subprocess
import sys
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from typing import Any

from fastapi import FastAPI

from oncue.__main__ import _extract_consent as extract_consent
from oncue.audio.recorder_engine import RecorderEngine
from oncue.audio.recording_bus import RecordingBus
from oncue.core import first_start, retention
from oncue.core.autostart_monitor import get_active_monitor
from oncue.core.config import AutoStopConfig
from oncue.core.paths import resolve_app_path
from oncue.core.recording_ai_choice import AIChoiceError, choice_from_message
from oncue.notetaker import first_start_api as nt_first_start
from oncue.notetaker import i18n as nt_i18n
from oncue.notetaker import recovery
from oncue.notetaker.settings_api import configured_mic
from oncue.server.recording import RecordingController, StartResult
from oncue.server.state import AppState, coach_status
from oncue.server.transcription import TranscriptionQueue
from oncue.websocket import hub, hub_core

logger = logging.getLogger("oncue.server")

START_WAIT_S = 10.0
# The notetaker stops by itself after this long on both tracks (RECORDER_AUTOSTOP_SILENCE_SECONDS overrides).
NOTETAKER_AUTOSTOP_SECONDS = 120.0
_CONSENT_LAYERS = ("notes", "notes_plus_assist")


class ServerRuntime:
    def __init__(
        self, state: AppState, sessions_dir: Path, audiotee_path: str, bar: BarSupervisor | None = None
    ) -> None:
        self.state = state
        self.bar = bar
        self.sessions_dir = sessions_dir
        self.audiotee_path = audiotee_path
        self.transcription = TranscriptionQueue(state, publish=self.publish_from_thread)
        self.controller = RecordingController(state, self.transcription, publish_state=self.publish_state)
        # Called with every start result: the armed Live coach attaches here (plan 1.5, rows 3 and 10).
        self.after_start: Callable[[StartResult], Awaitable[None]] | None = None
        # The prompt answers of the REST routes, wired by the app; the bar's answer goes through the same ones.
        self.prompt_yes: Callable[[str, str], Awaitable[Any]] | None = None
        self.prompt_no: Callable[[str], bool] | None = None
        # The downloader the app was given; ``None`` (started from source) manages no download, so nothing waits.
        self.model_downloader: Any = None

    def pending_consent(self) -> dict[str, Any] | None:
        """The open autostart prompt as the bar shows it; None when there is none or it went stale."""
        monitor = get_active_monitor()
        pending = monitor.pending_prompt() if monitor is not None else None
        if pending is None:
            return None
        return {
            "prompt_id": pending["prompt_id"],
            "app": pending["process"],
            "source": pending["source"],
            "offered_layers": hub_core.offered_layers(),
        }

    def state_message(self) -> dict:
        with self.state.lock:
            engine = self.state.recording.engine
            latest = self.state.transcription.latest
            auto_stop_s = self.state.recording.auto_stop_s
            pending = self.transcription.pending
            progress = self.state.transcription.progress
            waiting_for_model = self.state.transcription.waiting_for_model
        elapsed_s, directory, paused = 0.0, None, False
        markers: list[dict] = []
        tap = {"state": "ok", "attempts": 0}
        if engine is not None:
            snap = engine.snapshot()
            elapsed_s, directory, paused = round(snap.elapsed_s, 1), snap.directory, snap.paused
            markers = [{"offset_ms": m} for m in engine.markers]
            tap = {"state": snap.tap_state, "attempts": snap.tap_attempts}
        if engine is not None:
            phase = "recording"
        elif pending:
            phase = "transcribing"
        elif latest is not None:
            phase = latest["status"]
        else:
            phase = "idle"
        return {
            "type": "state",
            "phase": phase,
            "pending_consent": self.pending_consent(),
            "elapsed_s": elapsed_s,
            "directory": directory,
            "transcribing": pending,
            "transcription_progress": progress.snapshot() if progress is not None else None,
            "waiting_for_model": waiting_for_model,
            "session": latest["session"] if latest else None,
            "reason": latest["reason"] if latest else None,
            "can_reveal": sys.platform == "darwin",
            "paused": paused,
            "markers": markers,
            "tap": tap,
            "auto_stop_s": auto_stop_s if engine is None else None,
            "coach": coach_status(self.state),
            "silence_prompt": self.controller.silence_prompt(),
        }

    async def publish_state(self) -> None:
        await self.controller.broadcast(self.state_message())

    def publish_from_thread(self, loop: asyncio.AbstractEventLoop | None) -> None:
        if loop is None:
            return

        def _log_failure(future) -> None:
            exc = future.exception()
            if exc is not None:
                logger.error("Publishing state to clients failed: %s", exc)

        try:
            asyncio.run_coroutine_threadsafe(self.publish_state(), loop).add_done_callback(_log_failure)
        except RuntimeError as exc:  # event loop closed (server shutting down)
            logger.warning("Could not publish state, event loop is closed: %s", exc)

    def start_refusal(self) -> str | None:
        """Shared readiness check, also run before accepting a prompt's consent (plan 2.5)."""
        if not first_start.is_complete(first_start.read_state(first_start.default_path())):
            logger.info("Refused start: the first-start setup is not finished")
            return "first_start_required"
        if self.model_downloader is not None and self.model_downloader.status().get("state") != "ready":
            logger.info("Refused start: the speech model is not ready yet")
            return "model_downloading"
        return None

    async def handle_start(self, msg: dict) -> None:
        # Only a missing key means "nothing chosen"; an explicit null is "system default".
        mic_device = msg["mic"] if "mic" in msg else configured_mic()
        try:
            ai_choice = choice_from_message(msg)
        except AIChoiceError as exc:
            logger.info("Refused start: the AI service choice is not usable (%s)", type(exc).__name__)
            await self.controller.broadcast({"type": "error", "reason": nt_i18n.msg("ai_choice_refused")})
            return
        result = await self.start_recording(mic_device, consent=extract_consent(msg), ai_choice=ai_choice)
        if result.reason == "first_start_required":
            await self.controller.broadcast({"type": "error", "reason": nt_i18n.msg("first_start_required")})
        elif result.reason == "model_downloading":
            await self.controller.broadcast({"type": "error", "reason": nt_i18n.msg("model_downloading_block")})
        elif result.status == "consent_required":
            await self.controller.broadcast({"type": "error", "reason": nt_i18n.msg("consent_required")})
        elif result.status == "switching":
            await self.controller.broadcast({"type": "error", "reason": nt_i18n.msg("switch_blocked_switching")})
        elif result.reason == "ai_choice_not_stored":
            await self.controller.broadcast({"type": "error", "reason": nt_i18n.msg("ai_choice_refused")})
        elif result.status == "failed":
            await self.controller.broadcast({"type": "error", "reason": result.reason})

    async def start_recording(
        self,
        mic_device: Any,
        *,
        consent: tuple[bool, bool] | None = None,
        prompt: dict[str, Any] | None = None,
        ai_choice: dict[str, Any] | None = None,
    ) -> StartResult:
        """The one start path for every source (manual start, prompt Yes, bar); it waits for the model (plan 2.5)."""
        refusal = self.start_refusal()
        if refusal is not None:
            result = StartResult("failed", refusal)
        else:
            result = await self._start_engine(mic_device, consent=consent, prompt=prompt, ai_choice=ai_choice)
        if self.after_start is not None:
            await self.after_start(result)
            await self.publish_state()
        return result

    async def _start_engine(
        self, mic_device: Any, *, consent: tuple[bool, bool] | None, prompt: dict | None, ai_choice: Any = None
    ) -> StartResult:
        # Audio selection is per start; keep it out of the consent audit fields.
        prompt_fields = dict(prompt) if prompt is not None else None
        prospect_source = prompt_fields.pop("prospect_source", None) if prompt_fields is not None else None
        return await self.controller.start(
            lambda source: RecorderEngine(
                out_dir=str(self.sessions_dir),
                mic_device=mic_device,
                audiotee_path=self.audiotee_path,
                prospect_source=source if prospect_source is not None else None,
                auto_stop=AutoStopConfig.from_env(default_seconds=NOTETAKER_AUTOSTOP_SECONDS),
                bus=RecordingBus(),  # without it the Live coach can never attach to the recording
            ),
            prospect_source=prospect_source,
            consent=consent,
            prompt=prompt_fields,
            ai_choice=ai_choice,
        )

    async def start_for_prompt(self, consent: tuple[bool, bool], prompt: dict[str, Any]) -> StartResult:
        """The autostart prompt's Yes: the same first-start gate as a manual start."""
        return await self.start_recording(configured_mic(), consent=consent, prompt=prompt)

    async def handle_consent(self, msg: dict) -> None:
        """The bar's answer to the open prompt, through the same functions as the REST routes."""
        prompt_id, answer = msg.get("prompt_id"), msg.get("answer")
        layer = msg.get("layer", "notes")  # without a layer the bar's Yes means notes
        reason: str | None = "no_pending_prompt"
        valid = isinstance(prompt_id, str) and prompt_id and answer in ("yes", "no") and layer in _CONSENT_LAYERS
        if not valid:
            reason = "invalid_answer"
        elif answer == "yes" and self.prompt_yes is not None:
            outcome = await self.prompt_yes(prompt_id, layer)  # refuses a layer the prompt did not offer
            reason = None if outcome.layer is not None else (outcome.reason or "refused")
        elif answer == "no" and self.prompt_no is not None:
            reason = None if self.prompt_no(prompt_id) else "no_pending_prompt"
        if reason is not None:
            logger.info("Refused the bar's consent answer (%s): %s", answer, reason)
            await self.controller.broadcast({"type": "consent_failed", "prompt_id": prompt_id, "reason": reason})

    async def stop_for_prompt(self, prompt_id: str, trigger: str) -> None:
        """Finish only the recording owned by this accepted prompt, through the normal stop path."""
        if not isinstance(prompt_id, str) or not prompt_id:
            logger.info("Call ended (%s): invalid prompt id; nothing stopped.", trigger)
            return
        result = await self.controller.finalize(prompt_id=prompt_id)
        level = logging.INFO if result.ok or result.reason in ("not_recording", "prompt_mismatch") else logging.ERROR
        logger.log(level, "Call ended (%s, %s): %s.",
                   prompt_id, trigger, "recording finished" if result.ok else result.reason)

    async def shutdown(self) -> None:
        """Finish a running recording once; sessions waiting in the queue keep their marker."""
        rec = self.state.recording
        with self.state.lock:
            self.state.closing = True
        deadline = time.monotonic() + START_WAIT_S
        while rec.starting and time.monotonic() < deadline:
            await asyncio.sleep(0.05)
        result = await self.controller.finalize()
        await self.controller.wait_finalized()  # an earlier stop may still be in its report phase
        if result.ok:
            name = result.session_dir.name if result.session_dir else None
            logger.info("Shutdown: finished recording %s, it waits for transcription at the next start", name)
        elif result.reason == "not_recording":
            logger.info("Shutdown: no recording running")
        else:
            logger.error("Shutdown: the recording could not be finished cleanly: %s", result.reason)

    @contextlib.asynccontextmanager
    async def lifespan(self, _app: FastAPI) -> AsyncIterator[None]:
        loop = asyncio.get_running_loop()
        # a voice-test sample left by a quit during the download or a kill -9 is removed before anything serves
        nt_first_start.discard_voice_sample(nt_first_start.voice_sample_path(first_start.default_path()))
        recovery.recover_sessions(self.sessions_dir, self.transcription.enqueue, loop)
        await hub.start_services(
            one_server=True, on_call_ended=self.stop_for_prompt, on_prompt_event=self.controller.broadcast
        )
        if self.bar is not None:
            self.bar.start()
        # After recovery has marked what it queued; a task, so the first page does not wait for it.
        sweep = asyncio.create_task(asyncio.to_thread(retention.run_startup_sweep, self.sessions_dir))
        try:
            yield
        finally:
            await self.shutdown()
            if self.bar is not None:  # after the recording is finished, before the services (plan 2.3)
                await asyncio.to_thread(self.bar.stop)
            await hub.stop_services()
            await sweep  # a delete that is under way finishes before the process exits


class BarSupervisor:
    """The recording bar next to the server (plan 2.6): optional, so a missing bar never stops the server.

    The bar gets the server's port and pid (it quits by itself when the server is killed without a
    cleanup); the hotkey only when ``BAR_HOTKEY`` is set. ``stop`` kills it when it ignores SIGTERM for 5 s.
    """

    def __init__(self, executable: Path, port: int, environ: dict[str, str] | None = None, popen=subprocess.Popen):
        self.executable = executable
        self.port = port
        self.environ = os.environ if environ is None else environ
        self.popen = popen
        self.proc: Any = None

    def start(self) -> None:
        exe = self.executable
        if not exe.is_file() or not os.access(exe, os.X_OK):
            logger.warning("OnCue bar not started: %s is missing or not executable", exe)
            return
        cmd = [str(exe), "--port", str(self.port), "--parent-pid", str(os.getpid()), "--bar-only"]
        hotkey = self.environ.get("BAR_HOTKEY", "").strip()
        if hotkey:
            cmd += ["--hotkey", hotkey]
        try:
            log_dir = resolve_app_path("data/logs")
            log_dir.mkdir(parents=True, exist_ok=True)
            with (log_dir / "launcher-bar.log").open("ab") as log:
                self.proc = self.popen(cmd, stdout=log, stderr=log, stdin=subprocess.DEVNULL)
        except OSError as exc:
            logger.warning("OnCue bar not started: %s", exc)

    def stop(self) -> None:
        proc = self.proc
        if proc is None or proc.poll() is not None:
            return
        try:
            proc.terminate()
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
        except OSError as exc:
            logger.warning("OnCue bar could not be stopped: %s", exc)
