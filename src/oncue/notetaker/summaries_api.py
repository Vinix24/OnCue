"""Local-only routes for the summary forms of a recording: list, read and generate.

Generation is a background job. ``generate_summary`` blocks on the model, so ``POST`` starts it on a
worker thread and returns ``202`` with the job state at once. At most one job runs across the whole
server: a request for another session or form while one runs is refused with ``429`` and a
``Retry-After`` header (no queue, so a request never waits on a hidden backlog). A second ``POST``
for the session and form that is already running returns that running job, not a new one.

There is no page channel for these jobs, so ``GET /api/sessions/{id}/summaries`` is the source of
truth and the page polls it. Job states are kept in memory per router: ``running``, ``done`` and
``failed`` (with a machine-readable ``reason``). A new ``POST`` replaces a finished state.

Responses carry a short ``reason`` (``unknown_form``, ``transcript_missing``, ``generation_failed``,
``no_ai_service`` (nothing to summarise with: no own choice and no default; no job starts),
``not_summarised``, ``service_unavailable``, ``summary_corrupt``, ...) and never the model's error text
or any transcript content; the detail goes to the log.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from oncue.core import recording_library as lib
from oncue.core import recording_summaries as rs

logger = logging.getLogger(__name__)

_RETRY_AFTER_SECONDS = "10"


def _refusal(status: int, reason: str, headers: dict[str, str] | None = None) -> JSONResponse:
    return JSONResponse({"reason": reason}, status_code=status, headers=headers)


def _failure_reason(exc: Exception) -> str:
    if isinstance(exc, rs.UnknownSummaryFormError):
        return "unknown_form"
    if isinstance(exc, rs.SummaryTranscriptMissingError):
        return "transcript_missing"
    if isinstance(exc, rs.SummaryNotSummarisedError):
        return "not_summarised"
    if isinstance(exc, rs.SummaryNoServiceError):
        return "no_ai_service"
    if isinstance(exc, rs.SummaryServiceUnavailableError):
        return "service_unavailable"
    return "generation_failed"


def build_summaries_router(guard: Callable[[Request], None], sessions_dir: Callable[[], Path]) -> APIRouter:
    router = APIRouter()
    lock = threading.Lock()
    jobs: dict[tuple[str, str], dict[str, Any]] = {}

    def session_or_refusal(session_id: str) -> Path | JSONResponse:
        session = lib.resolve_session_dir(session_id, sessions_dir().resolve())
        if session is None:
            return _refusal(404, "recording_not_found")
        try:
            if lib.is_busy(session):
                return _refusal(409, "recording_in_progress")
        except OSError:
            logger.warning("Cannot read the recording state of session=%s", session_id, exc_info=True)
            return _refusal(500, "recording_unreadable")
        return session

    def run(session: Path, form: str) -> None:
        key = (session.name, form)
        update: dict[str, Any] = {"status": "done", "reason": None}
        try:
            rs.generate_summary(session, form)
        except Exception as exc:
            logger.warning("Summary job %s for session=%s failed (%s)", form, session.name, type(exc).__name__)
            update = {"status": "failed", "reason": _failure_reason(exc)}
        with lock:
            jobs[key].update(update)

    @router.get("/api/summary-forms")
    def forms(request: Request) -> JSONResponse:
        guard(request)
        return JSONResponse({"forms": [{"id": f, "label_key": rs.form_label_key(f)} for f in rs.form_ids()]})

    @router.get("/api/sessions/{session_id}/summaries")
    def summaries(request: Request, session_id: str) -> JSONResponse:
        guard(request)
        session = session_or_refusal(session_id)
        if isinstance(session, JSONResponse):
            return session
        try:
            existing = set(rs.list_summary_forms(session))
        except rs.SummaryError:
            logger.warning("Summaries folder of session=%s is not readable", session_id, exc_info=True)
            return _refusal(409, "summary_corrupt")
        except OSError:
            logger.warning("Cannot list the summaries of session=%s", session_id, exc_info=True)
            return _refusal(500, "summaries_unreadable")
        with lock:
            states = {f: dict(jobs[(session_id, f)]) for f in rs.form_ids() if (session_id, f) in jobs}
        rows = []
        for form in rs.form_ids():
            job = states.get(form)
            rows.append({
                "id": form,
                "label_key": rs.form_label_key(form),
                "exists": form in existing,
                "job": {"status": job["status"], "reason": job["reason"]} if job else None,
            })
        return JSONResponse({"session_id": session_id, "summaries": rows})

    @router.get("/api/sessions/{session_id}/summaries/{form}")
    def read(request: Request, session_id: str, form: str) -> JSONResponse:
        guard(request)
        session = session_or_refusal(session_id)
        if isinstance(session, JSONResponse):
            return session
        try:
            return JSONResponse(rs.read_summary(session, form), headers={"Cache-Control": "no-store"})
        except rs.UnknownSummaryFormError:
            return _refusal(404, "unknown_form")
        except rs.SummaryNotFoundError:
            return _refusal(404, "summary_not_found")
        except rs.SummaryError:
            logger.warning("Stored %s summary of session=%s is corrupt", form, session_id, exc_info=True)
            return _refusal(409, "summary_corrupt")
        except OSError:
            logger.warning("Cannot read the %s summary of session=%s", form, session_id, exc_info=True)
            return _refusal(500, "summaries_unreadable")

    @router.post("/api/sessions/{session_id}/summaries/{form}", status_code=202)
    def start(request: Request, session_id: str, form: str) -> JSONResponse:
        guard(request)
        session = session_or_refusal(session_id)
        if isinstance(session, JSONResponse):
            return session
        if form not in rs.form_ids():
            return _refusal(404, "unknown_form")
        try:
            transcript, _ = lib.read_transcript(session, truncate=False)
        except (OSError, UnicodeError, lib.RecordingLibraryError):
            logger.warning("Cannot read the transcript of session=%s", session_id, exc_info=True)
            return _refusal(409, "transcript_missing")
        if transcript is None or not transcript.strip():
            return _refusal(409, "transcript_missing")
        try:
            rs.ensure_ai_service(session)
        except rs.SummaryNoServiceError:
            return _refusal(409, "no_ai_service")
        key = (session_id, form)
        with lock:
            running = [k for k, job in jobs.items() if job["status"] == "running"]
            if key in running:
                return JSONResponse(dict(jobs[key]), status_code=202)
            if running:
                return _refusal(429, "summary_job_running", {"Retry-After": _RETRY_AFTER_SECONDS})
            jobs[key] = {"session_id": session_id, "form": form, "status": "running", "reason": None}
            state = dict(jobs[key])
            threading.Thread(target=run, args=(session, form), name=f"summary-{form}", daemon=True).start()
        return JSONResponse(state, status_code=202)

    return router
