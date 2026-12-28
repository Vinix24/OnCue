"""The recording controller: start, stop and the engine actions on one shared state.

Every transition reads and writes ``state.recording`` under ``state.lock`` and never
awaits while holding it; the slow engine calls run in a worker thread outside the lock.
"""

from __future__ import annotations

import asyncio
import logging
import os
import shutil
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from oncue.audio.capture import resolve_prospect_source
from oncue.audio.recorder_engine import EngineSnapshot, SessionIdExhaustedError
from oncue.audio.recording_bus import SPEAKER_LABELS, FrameSubscription
from oncue.core.config import AutoStopConfig, env, env_float
from oncue.core.consent import consent_tier, consent_tracking_enabled, must_block_start, record_consent
from oncue.core.recording_ai_choice import NOT_EXPLICIT, AIChoiceError, write_choice
from oncue.core.recording_library import PENDING_MARKER, RECORDING_MARKER, REPORT_PENDING_MARKER
from oncue.core.recording_trash import move_to_trash
from oncue.notetaker.sessions import clear_marker, one_line_reason, write_marker
from oncue.server.state import AppState
from oncue.server.transcription import TranscriptionQueue, remove_audio_if_due

logger = logging.getLogger("oncue.record_server")

# Q5 (plan 1.9): with Live coach on, this long a silence on both tracks asks "keep recording?",
# and no answer within the deadline stops the recording.
SILENCE_ASK_S = 600.0
SILENCE_ANSWER_S = 120.0
# Prospect track quiet this long while the microphone still carries sound asks "is the call over?"
# (RECORDER_PROSPECT_QUIET_ASK_SECONDS overrides; 0 or less switches it off).
PROSPECT_QUIET_ASK_S = 180.0

ENGINE_ACTIONS = {"pause": "pause", "resume": "resume", "mark": "add_marker"}


@dataclass(frozen=True)
class StartResult:
    """``status`` is ``started``, ``busy`` (a recording runs or starts), ``switching`` or ``failed``."""

    status: str
    reason: str | None = None

    @property
    def ok(self) -> bool:
        return self.status == "started"


@dataclass(frozen=True)
class StopResult:
    ok: bool
    reason: str | None = None  # "not_recording", "prompt_mismatch" or the engine's stop error
    session_dir: Path | None = None


@dataclass(frozen=True)
class SilenceAnswerResult:
    """``reason`` is ``not_pending`` or ``not_recording`` when ``ok`` is false; a refusal never claims success."""

    ok: bool
    reason: str | None = None


class NoLiveRecordingError(RuntimeError):
    """``attach_live`` found no running recording, or one that publishes no live audio."""


@dataclass(frozen=True)
class ConsumerAudio:
    """One consumer's subscriptions on the running recording (plan een-server, section 1.4).

    ``streams`` and ``speakers`` are in the same order. ``missing`` maps a requested label
    that gives no audio to the reason: a stream that never started is still subscribed (a
    recovered track then reaches the consumer), a label the recording does not have is not.
    """

    consumer: str
    streams: tuple[FrameSubscription, ...]
    speakers: tuple[str, ...]
    missing: dict[str, str]

    def close(self) -> None:
        """Unsubscribe this consumer's streams only; safe to call more than once."""
        for stream in self.streams:
            stream.stop()


def snapshot_dict(snap: EngineSnapshot) -> dict:
    return {
        "type": "level",
        "recording": snap.recording,
        "elapsed_s": round(snap.elapsed_s, 1),
        "directory": snap.directory,
        "tap": {"state": snap.tap_state, "attempts": snap.tap_attempts},
        "streams": [
            {
                "label": s.label,
                "db": None if s.display_db <= -120.0 else round(s.display_db, 1),
                "peak_db": None if s.peak_db <= -120.0 else round(s.peak_db, 1),
                "silent": s.silent,
                "started": s.started,
                "error": s.error,
            }
            for s in snap.streams
        ],
    }


class RecordingController:
    def __init__(
        self,
        state: AppState,
        transcription: TranscriptionQueue,
        publish_state: Callable[[], Awaitable[None]],
        on_stopped: Callable[[], None] | None = None,
    ) -> None:
        self._state = state
        self._transcription = transcription
        self._publish_state = publish_state
        self._on_stopped = on_stopped
        # Step 4 of the finalisation (plan 1.7): the Live coach's report; set once the coach exists.
        # It returns the report still running after its bound (None: done), which keeps the audio.
        self.finish_session: Callable[[Path], Awaitable[asyncio.Future[None] | None]] | None = None
        self._reading: set[str] = set()  # recordings whose late report still reads the audio
        self._finalizing: asyncio.Future[StopResult] | None = None
        self._running: set[asyncio.Future[StopResult]] = set()  # every finalisation not yet done

    async def broadcast(self, message: dict) -> None:
        for client in list(self._state.clients):
            try:
                await client.send_json(message)
            except Exception as exc:  # vnx-silent-except: a dead client is dropped, logged
                logger.info("Dropping websocket client after send failure: %s", exc)
                self._state.clients.discard(client)

    async def start(
        self,
        engine_factory: Callable[[str], Any],
        *,
        prospect_source: str | None = None,
        consent: tuple[bool, bool] | None = None,
        prompt: dict[str, Any] | None = None,
        ai_choice: dict[str, Any] | None = None,
    ) -> StartResult:
        """Start one recording; of several concurrent starts exactly one wins.

        ``consent`` is the ``(asked, given)`` answer of the consent card. Under ``CONSENT_TIER=strict``
        nothing starts without a Yes (``consent_required``). The answer is recorded once, with the
        recording's own session id; ``prompt`` adds the autostart prompt fields to that record.

        ``ai_choice`` (``recording_ai_choice``; ``None`` is not explicit) is stored in the session folder.

        ``engine_factory`` receives the resolved prospect source (``prospect_source``, else
        ``PROSPECT_SOURCE`` from ``.env``, normalised per platform). A factory that records the
        system mix, like the notetaker's manual REC, ignores it.
        """
        if must_block_start(bool(consent and consent[1])):
            logger.warning("CONSENT_TIER=strict: no recorded consent; the recording is not started")
            return StartResult("consent_required")
        source = resolve_prospect_source(env("PROSPECT_SOURCE", "blackhole"), {"prospect_source": prospect_source})
        # Read once per recording (a bad value fails the start before anything runs): the level
        # snapshots arrive at ~10 Hz under the state lock.
        try:
            threshold_db = AutoStopConfig.from_env().threshold_db("prospect")
            quiet_window_s = self._prospect_quiet_window()
        except ValueError as exc:
            logger.error("Recorder not started: invalid setting: %s", exc)
            return StartResult("failed", one_line_reason(exc))
        rec = self._state.recording
        with self._state.lock:
            if rec.switching:
                return StartResult("switching")
            if rec.engine is not None or rec.starting or rec.probing:
                return StartResult("busy")
            rec.starting = True
        try:
            engine = engine_factory(source)
            await asyncio.to_thread(engine.start)
        except SessionIdExhaustedError:
            logger.error("Recorder not started: no free session id")
            with self._state.lock:
                rec.starting = False
            return StartResult("failed", "session_id_exhausted")
        except Exception as exc:
            logger.exception("Recorder failed to start")
            with self._state.lock:
                rec.starting = False
            return StartResult("failed", one_line_reason(exc))
        with self._state.lock:
            rec.engine = engine
            rec.prompt_id = prompt.get("prompt_id") if prompt and consent == (True, True) else None
            rec.starting = False
            rec.auto_stop_s = None
            rec.coached, rec.silence_prompt, rec.silent_since, rec.silence_asked = False, None, None, False
            rec.prospect_heard, rec.prospect_quiet_since = False, None
            rec.prospect_threshold_db, rec.prospect_quiet_window_s = threshold_db, quiet_window_s
        directory = engine.snapshot().directory
        if directory:
            write_marker(Path(directory), RECORDING_MARKER)
            try:
                write_choice(Path(directory), ai_choice if ai_choice is not None else dict(NOT_EXPLICIT))
            except AIChoiceError as exc:
                logger.error("AI service choice not stored; the recording is discarded (%s)", type(exc).__name__)
                await self._discard_unstarted(engine, Path(directory))
                return StartResult("failed", "ai_choice_not_stored")
            if consent is not None:
                stored = record_consent(Path(directory).name, asked=consent[0], given=consent[1], **(prompt or {}))
                if stored is None and consent_tier() == "strict" and consent_tracking_enabled():
                    # Strict: a recording without a stored consent record counts as never started. The folder is
                    # removed, not trashed: a restored recording would have no consent proof.
                    logger.error("Consent record not stored under strict consent; the recording is discarded")
                    await self._discard_unstarted(engine, Path(directory), remove=True)
                    return StartResult("failed", "consent_not_stored")
        rec.broadcaster = asyncio.create_task(self._broadcast_levels())
        await self._publish_state()
        return StartResult("started")

    async def _discard_unstarted(self, engine: Any, directory: Path, *, remove: bool = False) -> None:
        """A recording whose AI choice or strict-consent record was not stored counts as never started.

        No queue, library entry or report. The engine is stopped without the normal finalisation. By default the
        folder goes to the trash (outside the library, the queue and recovery) and is removed when the trash
        refuses. With ``remove=True`` (no consent proof; a restored recording would lack it) the folder is removed
        directly. Only the folder this start created.
        """
        reason = "consent record" if remove else "AI choice"
        rec = self._state.recording
        with self._state.lock:
            if rec.engine is engine:
                rec.engine, rec.prompt_id = None, None
        if self._on_stopped is not None:
            self._on_stopped()
        try:
            await asyncio.to_thread(engine.stop)
        except Exception:
            logger.exception("Recorder failed to stop while discarding a recording without a stored %s", reason)
        for marker in (RECORDING_MARKER, PENDING_MARKER):
            clear_marker(directory, marker)  # trash refuses a busy folder
        if remove:
            shutil.rmtree(directory)
        else:
            try:
                move_to_trash(directory.parent, directory.name)
            except Exception:
                logger.exception("Could not trash the recording without a stored %s; removing its folder", reason)
                shutil.rmtree(directory)
        await self._publish_state()

    async def stop(self, *, auto_stop_s: int | None = None) -> StopResult:
        return await self.finalize(auto_stop_s=auto_stop_s)

    async def finalize(self, *, auto_stop_s: int | None = None, prompt_id: str | None = None) -> StopResult:
        """The only stop path. Unguarded duplicate stops await it; a prompt must own the current engine."""
        rec = self._state.recording
        with self._state.lock:
            if prompt_id is not None and (not prompt_id or prompt_id != rec.prompt_id):
                return StopResult(False, "prompt_mismatch")
            engine, rec.engine, running = rec.engine, None, self._finalizing
            rec.prompt_id = None
            if engine is not None:  # a count, so a switch waits until every session is final
                rec.stopping += 1
                running = self._finalizing = asyncio.get_running_loop().create_future()
                self._running.add(running)
                name = Path(engine.snapshot().directory or "").name
                if name:
                    rec.finalizing.add(name)
        if engine is None:
            if running is None or running.get_loop() is not asyncio.get_running_loop():
                return StopResult(False, "not_recording")
            return await asyncio.shield(running)
        try:
            result = await self._finalize(engine, auto_stop_s)
            running.set_result(result)
            return result
        except BaseException as exc:
            running.set_exception(exc)
            running.exception()  # retrieved here, so an unawaited future logs nothing
            raise
        finally:
            with self._state.lock:
                rec.stopping -= 1
                self._running.discard(running)
                if name not in self._reading:  # a late report keeps the recording busy until it is done
                    rec.finalizing.discard(name)
                if self._finalizing is running:
                    self._finalizing = None

    async def wait_finalized(self) -> None:
        """Wait for every finalisation still running, not only the last one (shutdown)."""
        loop = asyncio.get_running_loop()
        with self._state.lock:
            running = [f for f in self._running if f.get_loop() is loop]
        if running:
            await asyncio.gather(*(asyncio.shield(f) for f in running), return_exceptions=True)

    async def _finalize(self, engine: Any, auto_stop_s: int | None) -> StopResult:
        rec = self._state.recording
        broadcaster, rec.broadcaster = rec.broadcaster, None
        if broadcaster is not None and broadcaster is not asyncio.current_task():
            broadcaster.cancel()
        silence_task, rec.silence_task = rec.silence_task, None
        if silence_task is not None and silence_task is not asyncio.current_task():
            silence_task.cancel()
        with self._state.lock:
            rec.silence_prompt, rec.silent_since = None, None  # a late answer finds no question
            rec.prospect_quiet_since = None
        if self._on_stopped is not None:
            self._on_stopped()
        started_in = engine.snapshot().directory  # a failed stop still ends this recording's layer and report
        try:  # 1. finish the WAVs and metadata.json; the engine leaves .recording in place
            path = await asyncio.to_thread(engine.stop)
        except Exception as exc:
            logger.exception("Recorder failed to stop cleanly")
            reason = one_line_reason(exc)
            with self._state.lock:
                self._state.transcription.latest = {"session": None, "status": "failed", "reason": reason}
            if started_in:
                await self._finish_session(Path(started_in))
            await self._publish_state()
            return StopResult(False, reason)
        directory = Path(path) if path is not None else None
        with self._state.lock:
            rec.auto_stop_s = auto_stop_s
        await self.broadcast({"type": "stopped", "directory": path and str(path), "auto_stop_s": auto_stop_s})
        if directory is not None and directory.is_dir():
            # 2. durable before any optional work; at shutdown the next start queues it
            if self.finish_session is not None:  # the report may still read the audio
                write_marker(directory, REPORT_PENDING_MARKER)
            if self._state.closing:
                write_marker(directory)
            else:
                self._transcription.enqueue(directory, asyncio.get_running_loop())
            if (directory / PENDING_MARKER).exists():
                clear_marker(directory, RECORDING_MARKER)  # 3. the queue owns the recording now
            else:  # without it recovery would never see the folder again
                logger.error("No pending marker in %s: .recording stays so recovery queues it", directory.name)
            await self._finish_session(directory)  # 4. bounded inside; never touches the marker
        await self._publish_state()  # 5.
        return StopResult(True, session_dir=directory)

    async def _finish_session(self, directory: Path) -> None:
        if self.finish_session is None:
            return
        late = None
        try:
            late = await self.finish_session(directory)
        except Exception:
            logger.exception("The Live coach report of %s failed", directory.name)
        if late is None or late.done():
            self._report_released(directory)
            return
        with self._state.lock:  # trash refuses and the audio stays until the report is really done
            self._reading.add(directory.name)
            self._state.recording.finalizing.add(directory.name)
        late.add_done_callback(lambda _f: self._report_released(directory))

    def _report_released(self, directory: Path) -> None:
        """The report is done with the audio; transcription may have finished first."""
        try:
            clear_marker(directory, REPORT_PENDING_MARKER)
            remove_audio_if_due(directory)
        finally:
            with self._state.lock:
                if directory.name in self._reading:
                    self._reading.discard(directory.name)
                    self._state.recording.finalizing.discard(directory.name)

    def attach_live(self, consumer: str, labels: tuple[str, ...] = SPEAKER_LABELS) -> ConsumerAudio:
        """Subscribe ``consumer`` to each of ``labels`` on the running recording.

        Every label gets its own subscription for this consumer, so closing one consumer
        never silences another. Raises ``NoLiveRecordingError`` when no recording with a bus runs,
        and ``ValueError`` for an empty, unknown or repeated label.
        """
        if not labels or len(set(labels)) != len(labels) or any(lb not in SPEAKER_LABELS for lb in labels):
            raise ValueError(f"labels must be distinct values of {SPEAKER_LABELS}, got {labels!r}")
        # Under the state lock a stop cannot take the engine out between the check and the
        # subscribe; nothing in here awaits.
        with self._state.lock:
            engine = self._state.recording.engine
            if engine is None:
                raise NoLiveRecordingError("no recording is running")
            bus = engine.bus
            if bus is None:
                raise NoLiveRecordingError("the recording publishes no live audio")
            by_label = {stream.label: stream for stream in engine.snapshot().streams}
            streams: list[FrameSubscription] = []
            missing: dict[str, str] = {}
            for label in labels:
                stream = by_label.get(label)
                if stream is None:
                    missing[label] = "not part of this recording"
                    continue
                if not stream.started:
                    missing[label] = stream.error or "never started"
                streams.append(bus.subscribe(label, consumer=consumer))
        return ConsumerAudio(
            consumer=consumer,
            streams=tuple(streams),
            speakers=tuple(stream.label for stream in streams),
            missing=missing,
        )

    async def engine_action(self, action: str) -> None:
        engine = self._state.recording.engine
        if engine is None:
            logger.info("Ignored '%s': no recording in progress", action)
            return
        changed = await asyncio.to_thread(getattr(engine, ENGINE_ACTIONS[action]))
        if not changed:
            logger.info("Ignored '%s': does not fit the recording state", action)
            return
        await self._publish_state()

    def silence_prompt(self) -> dict[str, Any] | None:
        """The question as clients see it (a copy), or ``None`` when none was asked in this recording."""
        with self._state.lock:
            prompt = self._state.recording.silence_prompt
            return dict(prompt) if prompt is not None else None

    async def answer_silence(self, answer: str) -> SilenceAnswerResult:
        """``keep`` resolves the pending question once; ``stop`` finalises. Refused once the recording is gone."""
        if answer not in ("keep", "stop"):
            raise ValueError("answer must be 'keep' or 'stop'")
        rec = self._state.recording
        with self._state.lock:
            prompt = rec.silence_prompt
            if rec.engine is None:
                return SilenceAnswerResult(False, "not_recording")
            if prompt is None or prompt["state"] != "pending":
                return SilenceAnswerResult(False, "not_pending")
            if answer == "keep":
                prompt["state"] = "resolved"
                task, rec.silence_task = rec.silence_task, None
                rec.prospect_quiet_since = None  # a new question needs another full quiet window
        if answer == "stop":
            result = await self.stop()
            return SilenceAnswerResult(result.ok, result.reason)
        if task is not None:
            task.cancel()
        await self._publish_state()
        return SilenceAnswerResult(True)

    def _observe_silence(self, snap: EngineSnapshot) -> bool:
        """Feed one level snapshot; True when state changed (asked or auto-resolved; the caller publishes)."""
        rec = self._state.recording
        live = snap.recording and not snap.paused and bool(snap.streams)
        silent = snap.speech_seen and live and all(s.silent for s in snap.streams)
        now = time.monotonic()
        with self._state.lock:
            changed = self._observe_prospect_quiet(rec, snap, live, now)
            if not silent:
                rec.silent_since = None
                return changed
            if rec.silent_since is None:
                rec.silent_since = now
            prompt = rec.silence_prompt
            blocked = rec.silence_asked or (prompt is not None and prompt["state"] == "pending")
            if not rec.coached or blocked or now - rec.silent_since < SILENCE_ASK_S:
                return changed
            rec.silence_asked = True
            self._ask(rec, "silence", int(now - rec.silent_since))
        return True

    def _observe_prospect_quiet(self, rec: Any, snap: EngineSnapshot, live: bool, now: float) -> bool:
        """The second trigger (state lock held): prospect quiet while the microphone still speaks."""
        prospect = next((s for s in snap.streams if s.label == "prospect"), None)
        mic = next((s for s in snap.streams if s.label == "self"), None)
        if prospect is None or not live:
            rec.prospect_quiet_since = None
            return False
        # ``silent`` is also False in the tracker's start-up grace window; only a peak at or above the
        # auto-stop level for this track counts as the other side having been heard.
        heard = prospect.peak_db >= rec.prospect_threshold_db
        rec.prospect_heard = rec.prospect_heard or heard
        if not prospect.silent:
            rec.prospect_quiet_since = None
            prompt = rec.silence_prompt
            if prompt is None or prompt["reason"] != "prospect_quiet" or prompt["state"] != "pending":
                return False
            prompt["state"] = "resolved"  # the other side is clearly still there
            task, rec.silence_task = rec.silence_task, None
            if task is not None:
                task.cancel()
            return True
        # The tap state is deliberately not consulted: a finished call that leaves the window open reads
        # as a lost tap (exact zeros while the mic carries the room), and that is the case to ask about.
        window = rec.prospect_quiet_window_s
        if window <= 0 or not rec.prospect_heard:
            rec.prospect_quiet_since = None
            return False
        if rec.prospect_quiet_since is None:
            rec.prospect_quiet_since = now
        mic_now = mic is not None and not mic.silent
        prompt = rec.silence_prompt
        if prompt is not None and prompt["state"] == "pending":
            return False
        # Both tracks quiet belongs to the engine auto-stop and the coached question.
        if not mic_now or now - rec.prospect_quiet_since < window:
            return False
        self._ask(rec, "prospect_quiet", int(now - rec.prospect_quiet_since))
        return True

    @staticmethod
    def _prospect_quiet_window() -> float:
        raw = (os.getenv("RECORDER_PROSPECT_QUIET_ASK_SECONDS") or "").strip()
        if not raw:
            return PROSPECT_QUIET_ASK_S
        return float(env_float("RECORDER_PROSPECT_QUIET_ASK_SECONDS", PROSPECT_QUIET_ASK_S))

    def _ask(self, rec: Any, reason: str, silence_s: int) -> None:
        wall = time.time()
        rec.silence_prompt = {
            "reason": reason,
            "asked_at": wall,
            "deadline": wall + SILENCE_ANSWER_S,
            "silence_s": silence_s,
            "minutes": max(1, round(silence_s / 60)),
            "state": "pending",
        }
        rec.silence_task = asyncio.create_task(self._silence_deadline(rec.silence_prompt), name="silence-deadline")

    async def _silence_deadline(self, prompt: dict[str, Any]) -> None:
        """Owned by the controller, not a page: no answer in time finalises like STOP; the audio is kept."""
        await asyncio.sleep(SILENCE_ANSWER_S)
        with self._state.lock:
            if prompt["state"] != "pending":
                return
        logger.info("No answer to the keep-recording question: stopping the recording")
        await self.stop()

    async def _broadcast_levels(self) -> None:
        rec = self._state.recording
        while True:
            engine = rec.engine
            if engine is None:
                return
            snap = engine.snapshot()
            await self.broadcast(snapshot_dict(snap))
            if self._observe_silence(snap):
                await self._publish_state()
            if snap.auto_stop_s is not None:
                # Silence ended the call: finish exactly like the STOP button, from here
                # (the broadcaster is this task, so it must not cancel itself).
                rec.broadcaster = None
                await self.stop(auto_stop_s=snap.auto_stop_s)
                return
            await asyncio.sleep(0.1)
