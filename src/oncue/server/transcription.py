"""The transcription queue: one worker thread turns finished recordings into transcripts."""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections.abc import Callable
from pathlib import Path

from oncue.core.recording_library import REPORT_PENDING_MARKER, TRANSCRIPT_NAME, TRANSCRIPTION_FAILED_NAME
from oncue.modules.transcriber.backends import TranscriberModelNotReadyError
from oncue.notetaker.sessions import clear_marker, one_line_reason, write_marker, write_note
from oncue.notetaker.transcribe_progress import TranscriptionProgress
from oncue.notetaker.transcription import (
    keep_audio,
    remove_notetaker_audio,
    transcribe_session_dir,
    whisper_cpp_model_file,
)
from oncue.server.state import AppState

logger = logging.getLogger("oncue.record_server")


_audio_lock = threading.Lock()

# How often a job waiting for the speech model looks again.
MODEL_POLL_S = 1.0


def remove_audio_if_due(session_dir: Path) -> None:
    """Remove the audio when Keep audio is off and nothing reads it any more.

    Called by whichever of transcription and the report phase finishes last: it needs the
    transcript, no pending transcription and no ``.report-pending`` marker. Under one lock, so
    the two cannot both remove.
    """
    with _audio_lock:
        if keep_audio() or (session_dir / REPORT_PENDING_MARKER).exists():
            return
        if not (session_dir / TRANSCRIPT_NAME).is_file():
            return
        remove_notetaker_audio(session_dir)  # refuses on its own while a pending marker exists


class TranscriptionQueue:
    """Jobs and worker live on ``state.transcription``; ``publish`` tells the pages about a change."""

    def __init__(self, state: AppState, publish: Callable[[asyncio.AbstractEventLoop | None], None]) -> None:
        self._state = state
        self._publish = publish

    @property
    def pending(self) -> int:
        # unfinished_tasks counts a job from put() until task_done(), so there is no gap
        # between "queued" and "running" in which a page would see idle.
        return self._state.transcription.jobs.unfinished_tasks

    def enqueue(self, session_dir: Path, loop: asyncio.AbstractEventLoop | None) -> None:
        write_marker(session_dir)
        self.ensure_worker()
        self._state.transcription.jobs.put((session_dir, loop))

    def ensure_worker(self) -> None:
        with self._state.lock:
            worker = self._state.transcription.worker
            thread = worker["thread"]
            if thread is not None and thread.is_alive():
                return
            thread = threading.Thread(target=self._worker_loop, name="recorder-transcriber", daemon=True)
            worker["thread"] = thread
            thread.start()

    def _worker_loop(self) -> None:
        jobs = self._state.transcription.jobs
        while True:
            session_dir, loop = jobs.get()
            self.run_job(session_dir, loop)

    def run_job(self, session_dir: Path, loop: asyncio.AbstractEventLoop | None) -> None:
        session_id = session_dir.name
        jobs = self._state.transcription.jobs  # the queue this job came from, even if the state is reset meanwhile
        transcribed = False
        waited = False
        while True:
            progress = TranscriptionProgress(session_id, on_change=lambda: self._publish(loop))
            with self._state.lock:
                self._state.transcription.progress = progress
                self._state.transcription.waiting_for_model = False
            self._publish(loop)
            try:
                path = transcribe_session_dir(session_dir, progress)
                transcribed = True
                result = {"session": session_id, "status": "ready", "reason": None}
                logger.info("Transcript written: %s", path)
            except TranscriberModelNotReadyError as exc:
                # Not a failure: the marker stays, so a quit meanwhile queues the session again at the next start.
                if not waited:
                    logger.info("Transcription of %s waits for the speech model: %s", session_id, exc)
                waited = True
                if self._wait_for_model(loop):
                    continue
                jobs.task_done()
                return
            except Exception as exc:  # vnx-silent-except: logged with traceback and reported to the page
                logger.exception("Transcription of %s failed", session_dir)
                reason = one_line_reason(exc)
                result = {"session": session_id, "status": "failed", "reason": reason}
                write_note(session_dir / TRANSCRIPTION_FAILED_NAME, reason)
            break
        clear_marker(session_dir)
        if transcribed:
            remove_audio_if_due(session_dir)
        with self._state.lock:
            self._state.transcription.latest = result
            self._state.transcription.progress = None
        # task_done before publishing: the page must see the finished state, not a
        # job that still counts as pending.
        jobs.task_done()
        self._publish(loop)

    def _wait_for_model(self, loop: asyncio.AbstractEventLoop | None) -> bool:
        """Wait until the model the backend loads is on disk (True) or the server is closing (False).

        Starts no download: a failed one leaves the job waiting for a retry from the wizard or the next start.
        At least one poll passes before True, so a backend that still refuses is not retried in a tight loop.
        """
        with self._state.lock:
            self._state.transcription.progress = None
            self._state.transcription.waiting_for_model = True
        self._publish(loop)
        while not self._state.closing:
            time.sleep(MODEL_POLL_S)
            try:
                present = whisper_cpp_model_file().exists()
            except Exception:  # vnx-silent-except: logged; the retry raises it again and fails the job visibly
                logger.exception("Cannot resolve the speech model path")
                present = True
            if present:
                return not self._state.closing
        return False
