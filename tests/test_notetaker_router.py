"""The notetaker router built from injected state: routes, isolation, and the script still mounting it."""

from __future__ import annotations

import asyncio
import dataclasses
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, WebSocketDisconnect
from fastapi.testclient import TestClient

from oncue.notetaker.api import NotetakerState, build_router
from oncue.server.recording import RecordingController
from oncue.server.state import AppState
from oncue.server.transcription import TranscriptionQueue
from tests.test_recording_trash import retention_paths as retention_paths

REPO_ROOT = Path(__file__).resolve().parent.parent
SESSION_ID = "20261108-140300"
BASE = "http://127.0.0.1:8780"
GOOD_ORIGIN = {"origin": BASE}
EVIL_ORIGIN = {"origin": "http://evil.example"}


async def _no_publish() -> None:
    return None


async def _no_message(_msg: dict) -> None:
    return None


def _state(tmp_path: Path, **overrides) -> NotetakerState:
    app_state = AppState()
    sessions = tmp_path / "sessions"
    sessions.mkdir(parents=True, exist_ok=True)
    base = {
        "dashboard_dir": REPO_ROOT / "dashboard",
        "sessions_dir": lambda: sessions,
        "port": lambda: 8780,
        "state_message": lambda: {"phase": "idle", "elapsed_s": 0.0, "paused": False, "session": None},
        "model_downloader": lambda: None,
        "can_reveal": lambda: False,
        "feature_policy": lambda: None,
        "app_state": app_state,
        "controller": RecordingController(app_state, TranscriptionQueue(app_state, lambda _loop: None), _no_publish),
        "handle_start": _no_message,
        "handle_consent": _no_message,
    }
    return NotetakerState(**{**base, **overrides})


def _client(state: NotetakerState, host: str = "127.0.0.1") -> TestClient:
    app = FastAPI()
    app.include_router(build_router(state))
    return TestClient(app, base_url=BASE, client=(host, 50000))


def test_two_routers_do_not_share_a_recording(tmp_path) -> None:
    def message(phase: str, session: str | None):
        return lambda: {"phase": phase, "elapsed_s": 5.0, "paused": False, "session": session}

    first = _client(_state(tmp_path / "a", state_message=message("recording", None)))
    second = _client(_state(tmp_path / "b", state_message=message("idle", "20261108-140300")))
    assert first.get("/status").json()["phase"] == "recording"
    assert second.get("/status").json()["phase"] == "idle"
    assert second.get("/status").json()["session"] == "20261108-140300"
    assert first.get("/status").json()["session"] is None


def test_two_routers_list_their_own_sessions(tmp_path) -> None:
    state_a, state_b = _state(tmp_path / "a"), _state(tmp_path / "b")
    (state_a.sessions_dir() / SESSION_ID).mkdir()
    (state_a.sessions_dir() / SESSION_ID / "transcript.md").write_text("[00:01] Me: hi\n")
    assert [row["id"] for row in _client(state_a).get("/api/sessions").json()["sessions"]] == [SESSION_ID]
    assert _client(state_b).get("/api/sessions").json() == {"sessions": []}


def test_state_is_read_at_request_time(tmp_path) -> None:
    box = {"port": 8780}
    client = _client(_state(tmp_path, port=lambda: box["port"]))
    assert client.get("/status", headers=GOOD_ORIGIN).status_code == 200
    box["port"] = 9999
    assert client.get("/status", headers=GOOD_ORIGIN).status_code == 403


def test_state_is_immutable(tmp_path) -> None:
    with pytest.raises(dataclasses.FrozenInstanceError):
        _state(tmp_path).port = lambda: 1  # type: ignore[misc]


@pytest.mark.parametrize("path", ["/status", "/api/sessions", "/transcript", "/model", "/bar", "/api/update-check"])
def test_remote_client_is_refused(tmp_path, path) -> None:
    assert _client(_state(tmp_path), host="203.0.113.9").get(path).status_code == 403


@pytest.mark.parametrize("path", ["/status", "/api/sessions", "/api/entitlements", "/api/update-check"])
def test_foreign_origin_is_refused(tmp_path, path) -> None:
    assert _client(_state(tmp_path)).get(path, headers=EVIL_ORIGIN).status_code == 403


@pytest.mark.parametrize("session", ["..", "../x", "/etc", "20261108-140300/../x", ""])
def test_transcript_refuses_a_bad_session_id(tmp_path, session) -> None:
    assert _client(_state(tmp_path)).get("/transcript", params={"session": session}).status_code in (400, 404)


def test_transcript_of_a_missing_session_is_404(tmp_path) -> None:
    assert _client(_state(tmp_path)).get("/transcript", params={"session": SESSION_ID}).status_code == 404


def test_symlinked_session_folder_is_not_followed(tmp_path) -> None:
    state = _state(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "transcript.md").write_text("secret")
    (state.sessions_dir() / SESSION_ID).symlink_to(outside, target_is_directory=True)
    assert _client(state).get("/transcript", params={"session": SESSION_ID}).status_code == 404


def test_reveal_needs_json_and_macos(tmp_path) -> None:
    client = _client(_state(tmp_path))
    assert client.post("/reveal", content="x", headers={"content-type": "text/plain"}).status_code == 415
    assert client.post("/reveal", json={"session": SESSION_ID}).status_code == 404


def test_model_without_a_downloader_is_ready_and_a_failure_is_shown(tmp_path) -> None:
    assert _client(_state(tmp_path)).get("/model").json()["state"] == "ready"

    class Failed:
        def status(self) -> dict:
            return {"state": "failed", "error": "model_download_failed", "detail": "disk full"}

        def ensure(self) -> None:
            self.ensured = True

    failed = Failed()
    client = _client(_state(tmp_path, model_downloader=lambda: failed))
    body = client.get("/model").json()
    assert body["state"] == "failed"
    assert body["error"] != "model_download_failed"
    assert client.post("/model/retry").json()["state"] == "failed"
    assert failed.ensured is True


def test_unknown_tier_keeps_the_menu_locked(tmp_path) -> None:
    class Policy:
        def current_tier(self) -> str:
            return "mystery"

    body = _client(_state(tmp_path, feature_policy=lambda: Policy())).get("/api/entitlements").json()
    assert body["pro"] is False and body["tier"] == "mystery"


def test_unknown_language_catalog_is_404(tmp_path) -> None:
    assert _client(_state(tmp_path)).get("/i18n/xx.json").status_code == 404


@pytest.mark.parametrize(
    "path",
    ["/js/i18n.js", "/css/oncue-loader.css", "/first-start.js", "/css/first-start.css", "/css/app.css"]
    + ["/js/app-menu.js", "/js/constants.js", "/assets/oncue-mark.svg", "/", "/record", "/bar"],
)
def test_pages_and_assets_are_served(tmp_path, path) -> None:
    assert _client(_state(tmp_path)).get(path).status_code == 200


def test_consent_redirects_to_the_page_in_the_dashboard_folder(tmp_path) -> None:
    client = _client(_state(tmp_path, dashboard_dir=tmp_path))
    response = client.get("/consent", follow_redirects=False)
    assert response.status_code == 307 and response.headers["location"] == "/dashboard/consent.html"


def _session(tmp_path: Path, name: str, *files: str) -> None:
    folder = tmp_path / "sessions" / name
    folder.mkdir(parents=True)
    for file in files or ("transcript.md",):
        (folder / file).write_text("x", encoding="utf-8")


def test_trash_routes_delete_restore_and_delete_for_good(tmp_path) -> None:
    client = _client(_state(tmp_path))
    _session(tmp_path, "20261101-100000")
    _session(tmp_path, "20261102-100000")
    assert client.post("/api/sessions/20261101-100000/trash", headers=GOOD_ORIGIN).status_code == 200
    assert [s["id"] for s in client.get("/api/sessions").json()["sessions"]] == ["20261102-100000"]
    trash = client.get("/api/trash").json()
    assert trash["count"] == 1 and trash["items"][0]["id"] == "20261101-100000"
    assert client.post("/api/trash/20261101-100000/restore").status_code == 200
    assert client.get("/api/trash").json()["count"] == 0
    client.post("/api/sessions/20261101-100000/trash")
    assert client.delete("/api/trash/20261101-100000").status_code == 200
    assert client.get("/api/trash").json() == {"items": [], "count": 0}
    assert (tmp_path / "sessions" / "20261102-100000").is_dir()


def test_trash_routes_refuse_busy_unknown_malformed_and_foreign_requests(tmp_path) -> None:
    client = _client(_state(tmp_path))
    _session(tmp_path, "20261101-100000", "transcript.md", ".recording")
    assert client.post("/api/sessions/20261101-100000/trash").status_code == 409
    assert (tmp_path / "sessions" / "20261101-100000").is_dir()
    assert client.post("/api/sessions/20269999-000000/trash").status_code == 404
    assert client.post("/api/sessions/.trash/trash").status_code == 400
    assert client.delete("/api/trash/20261101-100000").status_code == 404
    assert client.post("/api/sessions/20261101-100000/trash", headers=EVIL_ORIGIN).status_code == 403
    assert client.delete("/api/trash/20261101-100000", headers=EVIL_ORIGIN).status_code == 403
    assert client.get("/api/trash", headers=EVIL_ORIGIN).status_code == 403
    assert _client(_state(tmp_path), host="10.0.0.5").get("/api/trash").status_code == 403


def test_trash_refuses_while_a_stop_is_running_and_accepts_legacy_ids(tmp_path) -> None:
    state = _state(tmp_path)
    client = _client(state)
    _session(tmp_path, "20261101-100000")
    _session(tmp_path, "live-coach-1")
    state.app_state.recording.finalizing.add("20261101-100000")
    assert client.post("/api/sessions/20261101-100000/trash").status_code == 409
    state.app_state.recording.finalizing.clear()
    assert client.post("/api/sessions/live-coach-1/trash").status_code == 200
    assert not (tmp_path / "sessions" / "live-coach-1").exists()
    assert client.post("/api/sessions/20261101-100000/trash").status_code == 200


def test_listing_the_trash_empties_expired_items(tmp_path) -> None:
    import datetime as dt

    from oncue.core import recording_trash

    client = _client(_state(tmp_path))
    _session(tmp_path, "20250101-100000")
    recording_trash.move_to_trash(tmp_path / "sessions", "20250101-100000", now=dt.datetime(2025, 1, 2, tzinfo=dt.UTC))
    assert client.get("/api/trash").json() == {"items": [], "count": 0}
    assert not (tmp_path / "sessions" / ".trash" / "20250101-100000").exists()


def test_a_restore_onto_a_taken_id_is_a_conflict(tmp_path) -> None:
    client = _client(_state(tmp_path))
    _session(tmp_path, "20261101-100000")
    client.post("/api/sessions/20261101-100000/trash")
    _session(tmp_path, "20261101-100000")
    assert client.post("/api/trash/20261101-100000/restore").status_code == 409


def test_a_start_right_after_a_stop_on_one_socket_does_not_wait_for_the_report(tmp_path) -> None:
    order: list[str] = []
    done, started = threading.Event(), asyncio.Event()

    class SlowStop:  # the stop's report phase ends only once the start went through
        async def stop(self) -> None:
            try:
                await asyncio.wait_for(started.wait(), 5)
            except TimeoutError:
                order.append("start waited")
            order.append("stop done")
            done.set()

    async def handle_start(_msg: dict) -> None:
        order.append("start")
        started.set()

    client = _client(_state(tmp_path, controller=SlowStop(), handle_start=handle_start))
    with client.websocket_connect("/ws", headers=GOOD_ORIGIN) as ws:
        ws.receive_json()
        ws.send_json({"action": "stop"})
        ws.send_json({"action": "start"})
        assert done.wait(10)
    assert order == ["start", "stop done"]


def test_a_start_buffered_behind_a_stop_finds_the_old_recording_gone(tmp_path) -> None:
    results: list[str] = []
    state = _state(tmp_path)

    def refuse(_source: str):
        raise OSError("no microphone")

    async def handle_start(_msg: dict) -> None:  # the real controller decides: busy or past the old engine
        results.append((await state.controller.start(refuse)).status)

    async def none(*_args) -> None: ...

    async def receive() -> dict:  # stop and start are buffered: reading them never yields to the loop
        if actions == ["stop", "start"]:  # the recording runs once the socket is open
            state.app_state.recording.engine = SimpleNamespace(stop=lambda: None, snapshot=lambda: old)
        if not actions:
            raise WebSocketDisconnect()
        return {"action": actions.pop(0)}

    actions = ["stop", "start"]
    calls = {"accept": none, "send_json": none, "receive_json": receive}
    socket = type("Socket", (), {"headers": {}, **{k: staticmethod(f) for k, f in calls.items()}})()
    router = build_router(dataclasses.replace(state, handle_start=handle_start))
    endpoint = next(route.endpoint for route in router.routes if route.path == "/ws")
    old = SimpleNamespace(directory=None)

    asyncio.run(endpoint(socket))
    assert results == ["failed"]  # not "busy": the stop took the old engine before the start read it
