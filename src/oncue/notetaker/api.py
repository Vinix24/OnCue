"""The notetaker's HTTP routes as a router built from injected state.

``build_router(state)`` returns a fresh ``APIRouter``; every handler reads what
it needs from the ``NotetakerState`` it was built with, never from a module
global, so two routers built from two states share nothing. The runner mounts
the router on its own app and keeps owning the lifespan, the run file and the
port. The recorder socket drives the ``RecordingController`` of the state it was
built with. The first-start wizard routes are not here yet.
"""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import os
import re
import subprocess
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response

from oncue.audio.capture import get_default_input_device, list_audio_devices
from oncue.auth.license_format import FREE_FEATURES, TIER_FEATURES
from oncue.core import i18n, recording_folders, recording_trash, update_check
from oncue.core.recording_library import (
    SESSION_ID_RE,
    TRANSCRIPT_NAME,
    InvalidRecordingIdError,
    InvalidTitleError,
    RecordingBusyError,
    RecordingLibraryError,
    RecordingNotFoundError,
    library_listing,
    rename_recording,
    report_for,
    reports_index,
    resolve_session_dir,
    session_summary,
    summary_fields,
)
from oncue.notetaker import i18n as nt_i18n
from oncue.notetaker.ai_services_api import build_ai_services_router
from oncue.notetaker.calendar_api import build_calendar_router
from oncue.notetaker.download_api import build_download_router
from oncue.notetaker.folders_api import build_folders_router, folder_errors
from oncue.notetaker.import_api import build_import_router
from oncue.notetaker.sessions import one_line_reason
from oncue.notetaker.settings_api import build_settings_router
from oncue.notetaker.summaries_api import build_summaries_router
from oncue.server.recording import ENGINE_ACTIONS, RecordingController, snapshot_dict
from oncue.server.state import AppState, coach_status

logger = logging.getLogger("oncue.record_server")

_TRANSCRIPT_LINE_RE = re.compile(r"^\[[\d:]+\] ([^:()\[\]]+): ")

# (url path, file under the dashboard folder, media type); each is served as plain text.
_STATIC_FILES = (
    ("/js/i18n.js", "js/i18n.js", "text/javascript"),
    ("/css/oncue-loader.css", "css/oncue-loader.css", "text/css"),
    ("/first-start.js", "first-start.js", "text/javascript"),
    ("/css/first-start.css", "css/first-start.css", "text/css"),
    ("/css/app.css", "css/app.css", "text/css"),
    ("/css/shell-tokens.css", "css/shell-tokens.css", "text/css"),
    ("/js/app-menu.js", "notetaker/app-menu.js", "text/javascript"),
    ("/js/coach-toggle.js", "js/coach-toggle.js", "text/javascript"),
    ("/js/constants.js", "js/constants.js", "text/javascript"),
    ("/js/provider-form.js", "notetaker/provider-form.js", "text/javascript"),
    ("/js/ai-services.js", "notetaker/ai-services.js", "text/javascript"),
    ("/js/ai-choice.js", "notetaker/ai-choice.js", "text/javascript"),
    ("/js/settings.js", "notetaker/settings.js", "text/javascript"),
    ("/css/settings.css", "css/settings.css", "text/css"),
)


# The catalog sections a page may fetch: the notetaker's own and the Live coach's.
I18N_SECTIONS = ("recorder", "library", "first_start", "menu", "app", "autostart", "settings", "native_menu")


@dataclass(frozen=True)
class NotetakerState:
    """What the routes need from the runner, each read at request time."""

    dashboard_dir: Path
    sessions_dir: Callable[[], Path]
    port: Callable[[], int]
    state_message: Callable[[], dict]
    model_downloader: Callable[[], Any]
    can_reveal: Callable[[], bool]
    feature_policy: Callable[[], Any]
    app_state: AppState
    controller: RecordingController
    # The start gates (first-start, model download, open question) and the consent answer stay with the runner.
    handle_start: Callable[[dict], Awaitable[None]]
    handle_consent: Callable[[dict], Awaitable[None]]
    # Re-reads NOTETAKER_AUTOSTART after the Recording tab saved it; ``None`` leaves the monitor as it is.
    restart_autostart: Callable[[], Awaitable[None]] | None = None
    # Puts an imported session on the transcription queue; ``None`` makes the import route answer 503.
    enqueue_transcription: Callable[[Path, asyncio.AbstractEventLoop | None], None] | None = None


def require_local(request: Request) -> None:
    host = request.client.host if request.client else ""
    try:
        is_loopback = ipaddress.ip_address(host).is_loopback
    except ValueError:
        is_loopback = False
    if not is_loopback:
        raise HTTPException(status_code=403, detail=nt_i18n.msg("local_only"))


def origin_allowed(origin: str | None, port: int) -> bool:
    """No Origin (local script, test client) passes: a browser always sends one."""
    if origin is None:
        return True
    return origin in {f"http://127.0.0.1:{port}", f"http://localhost:{port}"}


def guard_local(request: Request, port: int) -> None:
    """Loopback client and no foreign browser origin."""
    require_local(request)
    if not origin_allowed(request.headers.get("origin"), port):
        raise HTTPException(status_code=403, detail=nt_i18n.msg("local_only"))


def build_router(state: NotetakerState) -> APIRouter:
    router = APIRouter()
    supported = i18n.supported_languages()

    def guard(request: Request) -> None:
        guard_local(request, state.port())

    router.include_router(
        build_settings_router(guard, lambda: state.dashboard_dir.parent / "CHANGELOG.md", state.restart_autostart)
    )
    router.include_router(build_ai_services_router(guard))
    router.include_router(build_calendar_router(guard))
    router.include_router(build_folders_router(guard, state.sessions_dir))
    router.include_router(build_download_router(guard, state.sessions_dir))
    router.include_router(build_summaries_router(guard, state.sessions_dir))
    router.include_router(build_import_router(guard, state.sessions_dir, state.enqueue_transcription))

    def resolve_session(session_id: str | None) -> Path:
        """Resolve a session id to a directory strictly inside the sessions dir."""
        if not session_id or not SESSION_ID_RE.fullmatch(session_id):
            raise HTTPException(status_code=400, detail=nt_i18n.msg("invalid_session"))
        session_dir = resolve_session_dir(session_id, state.sessions_dir().resolve())
        if session_dir is None:
            raise HTTPException(status_code=404, detail=nt_i18n.msg("session_not_found"))
        return session_dir

    def page(path: Path) -> HTMLResponse:
        html = path.read_text(encoding="utf-8").replace('<html lang="en">', f'<html lang="{nt_i18n.language()}">', 1)
        return HTMLResponse(html)

    @router.get("/api/sessions")
    def api_sessions(request: Request, q: str | None = None, folder_id: str | None = None) -> JSONResponse:
        """The library rows; with ``q`` only title or transcript hits, each with its matching line."""
        guard(request)
        with folder_errors():
            rows, unavailable = library_listing(
                state.sessions_dir().resolve(), nt_i18n.language(), q, folder_id=folder_id,
            )
        body: dict[str, Any] = {"sessions": rows}
        if unavailable:
            body["folders_unavailable"] = True
        return JSONResponse(body)

    @router.post("/api/sessions/{session_id}/rename")
    async def api_rename_session(request: Request, session_id: str) -> JSONResponse:
        guard(request)
        try:
            body = await request.json()
        except ValueError:
            raise HTTPException(status_code=400, detail=nt_i18n.msg("invalid_request")) from None
        title = body.get("title") if isinstance(body, dict) else None
        try:
            stored = rename_recording(state.sessions_dir().resolve(), session_id, title)
        except InvalidRecordingIdError:
            raise HTTPException(status_code=400, detail=nt_i18n.msg("invalid_session")) from None
        except InvalidTitleError:
            raise HTTPException(status_code=400, detail=nt_i18n.msg("invalid_title")) from None
        except RecordingNotFoundError:
            raise HTTPException(status_code=404, detail=nt_i18n.msg("session_not_found")) from None
        except RecordingBusyError:
            raise HTTPException(status_code=409, detail=nt_i18n.msg("rename_busy")) from None
        except RecordingLibraryError as exc:
            logger.error("Rename of %s failed: %s", session_id, exc)
            raise HTTPException(status_code=500, detail=nt_i18n.msg("invalid_request")) from None
        return JSONResponse({"id": session_id, "title": stored})

    def trash_call(request: Request, action: Callable[..., None], *args: Any) -> JSONResponse:
        """Run one trash action; each refusal becomes its own HTTP error, never a silent success."""
        guard(request)
        try:
            action(state.sessions_dir().resolve(), *args)
        except InvalidRecordingIdError:
            raise HTTPException(status_code=400, detail=nt_i18n.msg("invalid_session")) from None
        except recording_trash.NotTrashableError:
            raise HTTPException(status_code=400, detail=nt_i18n.msg("trash_unsupported")) from None
        except RecordingNotFoundError:
            raise HTTPException(status_code=404, detail=nt_i18n.msg("session_not_found")) from None
        except RecordingBusyError:
            raise HTTPException(status_code=409, detail=nt_i18n.msg("session_busy")) from None
        except recording_trash.RecordingConflictError:
            raise HTTPException(status_code=409, detail=nt_i18n.msg("session_conflict")) from None
        except (RecordingLibraryError, OSError) as exc:
            logger.error("Trash action failed: %s", exc)
            raise HTTPException(status_code=500, detail=nt_i18n.msg("trash_failed")) from None
        return JSONResponse({"ok": True})

    @router.get("/api/trash")
    def api_trash(request: Request) -> JSONResponse:
        guard(request)
        sessions = state.sessions_dir().resolve()
        # The menu asks on every page, so this also keeps the 30 days when the app stays open for weeks.
        try:
            recording_trash.purge_expired_trash(sessions)
        except OSError as exc:
            logger.error("Trash expiry failed: %s", exc)
        items = recording_trash.list_trash(sessions)
        return JSONResponse({"items": items, "count": len(items)})

    @router.post("/api/sessions/{session_id}/trash")
    def api_session_trash(request: Request, session_id: str) -> JSONResponse:
        guard(request)
        # A recording being finalised (also its report phase) may not be moved; any other may.
        with state.app_state.lock:
            finalising = session_id in state.app_state.recording.finalizing
        if finalising:
            raise HTTPException(status_code=409, detail=nt_i18n.msg("session_busy"))
        return trash_call(request, recording_trash.move_to_trash, session_id)

    @router.post("/api/trash/{session_id}/restore")
    def api_trash_restore(request: Request, session_id: str) -> JSONResponse:
        return trash_call(request, recording_trash.restore_from_trash, session_id)

    @router.delete("/api/trash/{session_id}")
    def api_trash_delete(request: Request, session_id: str) -> JSONResponse:
        return trash_call(request, recording_trash.delete_from_trash, session_id)

    @router.get("/api/sessions/{session_id}")
    def api_session(request: Request, session_id: str) -> JSONResponse:
        guard(request)
        session_dir = resolve_session(session_id)
        report = report_for(session_id, reports_index(state.sessions_dir().resolve()))
        row = session_summary(session_dir, report, nt_i18n.language())
        if row is None:
            raise HTTPException(status_code=404, detail=nt_i18n.msg("session_not_found"))
        with folder_errors():
            assignments, folders_ok = recording_folders.display_assignments(state.sessions_dir().resolve())
        row["folder_id"] = assignments.get(session_id)
        transcript_path = session_dir / TRANSCRIPT_NAME
        text = transcript_path.read_text(encoding="utf-8") if transcript_path.is_file() else None
        speakers: list[str] = []
        for line in (text or "").splitlines():
            match = _TRANSCRIPT_LINE_RE.match(line)
            if match and match.group(1) not in speakers:
                speakers.append(match.group(1))
        body = {**row, "speakers": speakers, "transcript": text, "summary": summary_fields(report)}
        if not folders_ok:
            body["folders_unavailable"] = True
        return JSONResponse(body)

    @router.get("/")
    def index() -> HTMLResponse:
        """The library. It shows the model download progress itself (first start), so no redirect is needed."""
        return page(state.dashboard_dir / "library.html")

    @router.get("/first-start")
    def first_start_page(request: Request) -> HTMLResponse:
        guard(request)
        return page(state.dashboard_dir / "first-start.html")

    @router.get("/settings")
    def settings_page() -> HTMLResponse:
        """The settings dialog alone, for the app's own settings window."""
        return page(state.dashboard_dir / "settings.html")

    @router.get("/consent")
    def consent_page() -> RedirectResponse:
        # The CSP's base-uri 'none' forbids <base>, so the page is served from the folder its paths are relative to.
        return RedirectResponse("/dashboard/consent.html")

    @router.get("/record")
    def record_page() -> HTMLResponse:
        return page(state.dashboard_dir / "recorder.html")

    @router.get("/api/config")
    def page_config() -> JSONResponse:
        """The language the page follows and whether this route can hand over to Live coach."""
        from oncue import __version__

        return JSONResponse(
            {
                **i18n.language_config(),
                "can_switch_route": False,
                "version": __version__,
            }
        )

    @router.get("/api/update-check")
    def api_update_check(request: Request) -> JSONResponse:
        """One GitHub release lookup, only when the page's button calls it (ADR-006 point 7)."""
        guard(request)
        return JSONResponse(update_check.check_for_updates(lang=nt_i18n.language()))

    def _static_route(url: str, relative: str, media_type: str) -> None:
        def serve() -> PlainTextResponse:
            text = (state.dashboard_dir / relative).read_text(encoding="utf-8")
            return PlainTextResponse(text, media_type=media_type)

        router.add_api_route(url, serve, methods=["GET"], name=f"static{url.replace('/', '_')}")

    for static_url, static_relative, static_type in _STATIC_FILES:
        _static_route(static_url, static_relative, static_type)

    @router.get("/assets/oncue-mark.svg")
    def oncue_mark() -> Response:
        """The same mark the dashboard serves, used as the notetaker's favicon."""
        mark = (state.dashboard_dir / "assets" / "oncue-mark.svg").read_text(encoding="utf-8")
        return Response(content=mark, media_type="image/svg+xml")

    @router.get("/api/entitlements")
    def api_entitlements(request: Request) -> JSONResponse:
        """Read-only: the active tier and its feature ids. Never exposes key material.

        Same contract as the hub's /api/v1/license/features. An unknown tier falls back
        to FREE_FEATURES: the answer decides whether the menu unlocks Pro, so a failed
        or unreadable tier must stay locked, never open.
        """
        guard(request)
        tier = state.feature_policy().current_tier()
        return JSONResponse(
            {
                "tier": tier,
                "pro": tier in {"pro", "enterprise"},
                "features": sorted(TIER_FEATURES.get(tier, FREE_FEATURES)),
            }
        )

    @router.get("/i18n/{language}.json")
    def i18n_catalog(language: str) -> JSONResponse:
        """The page sections (recorder, library, menu) of a language catalog, in the file layout i18n.js fetches."""
        if language not in supported:
            raise HTTPException(status_code=404, detail=nt_i18n.msg("invalid_request"))
        catalog = i18n.load_catalog(language)
        return JSONResponse({section: catalog.get(section, {}) for section in I18N_SECTIONS})

    @router.get("/bar")
    def bar(request: Request) -> HTMLResponse:
        require_local(request)
        return HTMLResponse((state.dashboard_dir / "bar.html").read_text(encoding="utf-8"))

    @router.get("/silence")
    def silence_page(request: Request) -> HTMLResponse:
        require_local(request)
        return page(state.dashboard_dir / "silence.html")

    @router.get("/status")
    def status(request: Request) -> JSONResponse:
        guard(request)
        message = state.state_message()
        return JSONResponse(
            {
                "app": "oncue",
                "phase": message["phase"],
                "elapsed_s": message["elapsed_s"],
                "paused": message["paused"],
                "session": message["session"],
                "coach": coach_status(state.app_state),
                "silence_prompt": state.controller.silence_prompt(),
                "pid": os.getpid(),
            }
        )

    @router.post("/api/recording/silence-answer")
    async def silence_answer(request: Request) -> JSONResponse:
        """Answer the keep-recording question (plan 1.9); an answer with nothing to answer is a 409."""
        guard(request)
        try:
            body = await request.json()
            answer = body.get("answer") if isinstance(body, dict) else None
            result = await state.controller.answer_silence(answer)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="answer must be 'keep' or 'stop'") from exc
        if not result.ok:
            raise HTTPException(status_code=409, detail=result.reason)
        return JSONResponse({"ok": True})

    @router.get("/model")
    def model_status(request: Request) -> JSONResponse:
        require_local(request)
        downloader = state.model_downloader()
        if downloader is None:
            return JSONResponse({"state": "ready", "done": 0, "total": 0, "error": None})
        model = downloader.status()
        if model.get("error"):
            # The downloader reports a language-neutral code; the page shows the catalog text.
            model["error"] = nt_i18n.msg(model["error"], detail=model.get("detail", ""))
        return JSONResponse(model)

    @router.post("/model/retry")
    def model_retry(request: Request) -> JSONResponse:
        guard(request)
        downloader = state.model_downloader()
        if downloader is not None:
            downloader.ensure()
        return model_status(request)

    @router.get("/devices")
    def devices() -> JSONResponse:
        mics = [
            {"index": d["index"], "name": d.get("name", str(d["index"]))}
            for d in list_audio_devices()
            if int(d.get("max_input_channels", 0) or 0) > 0
        ]
        default = get_default_input_device()
        return JSONResponse({"mics": mics, "default_index": default["index"] if default else None})

    @router.get("/transcript")
    def transcript(request: Request, session: str | None = None) -> PlainTextResponse:
        require_local(request)
        path = resolve_session(session) / TRANSCRIPT_NAME
        if not path.is_file():
            raise HTTPException(status_code=404, detail=nt_i18n.msg("no_transcript_yet"))
        return PlainTextResponse(path.read_text(encoding="utf-8"))

    @router.post("/reveal")
    async def reveal(request: Request) -> JSONResponse:
        guard(request)
        content_type = request.headers.get("content-type", "").split(";")[0].strip().lower()
        if content_type != "application/json":
            raise HTTPException(status_code=415, detail=nt_i18n.msg("content_type_json"))
        if not state.can_reveal():
            raise HTTPException(status_code=404, detail=nt_i18n.msg("reveal_macos_only"))
        try:
            body = await request.json()
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=nt_i18n.msg("invalid_request")) from exc
        session_dir = resolve_session(body.get("session") if isinstance(body, dict) else None)
        target = session_dir / TRANSCRIPT_NAME
        if not target.is_file():
            target = session_dir
        try:
            await asyncio.to_thread(
                subprocess.run, ["open", "-R", str(target)], check=True, capture_output=True, timeout=10
            )
        except (OSError, subprocess.SubprocessError) as exc:
            logger.error("open -R %s failed: %s", target, exc)
            detail = nt_i18n.msg("reveal_failed_detail", reason=one_line_reason(exc))
            raise HTTPException(status_code=500, detail=detail) from exc
        return JSONResponse({"revealed": str(target)})

    stops: set[asyncio.Task] = set()

    def _stop_done(task: asyncio.Task) -> None:
        stops.discard(task)
        if not task.cancelled() and task.exception() is not None:
            logger.error("Stop failed", exc_info=task.exception())

    @router.websocket("/ws")
    async def ws(websocket: WebSocket) -> None:
        if not origin_allowed(websocket.headers.get("origin"), state.port()):
            logger.warning("Refused websocket from origin %s", websocket.headers.get("origin"))
            await websocket.close(code=1008)
            return
        await websocket.accept()
        app_state = state.app_state
        app_state.clients.add(websocket)
        try:
            await websocket.send_json(state.state_message())
            engine = app_state.recording.engine
            if engine is not None:
                await websocket.send_json(snapshot_dict(engine.snapshot()))
            while True:
                msg = await websocket.receive_json()
                action = msg.get("action")
                if app_state.closing:
                    logger.warning("Refused websocket action %r: the server is shutting down", action)
                    await websocket.send_json({"type": "error", "reason": nt_i18n.msg("shutting_down")})
                    continue
                if action == "start":
                    await state.handle_start(msg)
                elif action == "stop":  # a task: a start right after must not wait for the report
                    stop = asyncio.create_task(state.controller.stop())
                    stops.add(stop)
                    stop.add_done_callback(_stop_done)
                    await asyncio.sleep(0)  # the stop takes the engine now, before a buffered start reads it
                elif action == "consent":
                    await state.handle_consent(msg)
                elif action in ENGINE_ACTIONS:
                    await state.controller.engine_action(action)
        except WebSocketDisconnect:
            pass
        finally:
            app_state.clients.discard(websocket)

    return router
