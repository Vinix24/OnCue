"""AppState, RecordingController and TranscriptionQueue, and the notetaker /ws over the router."""

from __future__ import annotations

import asyncio
import threading
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from oncue.audio.recorder_engine import EngineSnapshot, StreamSnapshot
from oncue.notetaker.api import NotetakerState, build_router
from oncue.server import transcription as server_transcription
from oncue.server.recording import RecordingController
from oncue.server.state import AppState, get_state, reset_state_for_tests
from oncue.server.transcription import TranscriptionQueue
from oncue.websocket import hub_core

REPO_ROOT = Path(__file__).resolve().parent.parent
BASE = "http://127.0.0.1:8780"


class FakeEngine:
    def __init__(self, directory: Path | None = None, lock: threading.Lock | None = None, stop_error=None) -> None:
        self.directory = directory
        self.lock = lock
        self.stop_error = stop_error
        self.started = threading.Event()
        self.release = threading.Event()
        self.release.set()
        self.lock_held_in_start: list[bool] = []

    def start(self) -> None:
        if self.directory is not None:  # the real engine creates its folder; the AI choice is stored in it
            self.directory.mkdir(parents=True, exist_ok=True)
        if self.lock is not None:
            self.lock_held_in_start.append(self.lock.locked())
        self.started.set()

    def snapshot(self) -> EngineSnapshot:
        return EngineSnapshot(
            recording=True,
            elapsed_s=1.0,
            directory=str(self.directory) if self.directory else None,
            streams=[StreamSnapshot(label="self", display_db=-30.0, peak_db=-20.0, silent=False, started=True)],
        )

    def stop(self) -> Path | None:
        self.release.wait(timeout=5)
        if self.stop_error is not None:
            raise self.stop_error
        return self.directory


def _controller(state: AppState, published: list | None = None):
    queue = TranscriptionQueue(state, lambda _loop: None)
    queue.ensure_worker = lambda: None  # type: ignore[method-assign]  # no thread: the jobs stay inspectable

    async def publish() -> None:
        if published is not None:
            published.append(state.lock.locked())

    return RecordingController(state, queue, publish), queue


def test_two_concurrent_starts_exactly_one_wins(tmp_path) -> None:
    state = AppState()
    controller, _ = _controller(state)
    made: list[FakeEngine] = []

    def factory(_source: str) -> FakeEngine:
        engine = FakeEngine(tmp_path / "s1")
        made.append(engine)
        return engine

    async def run():
        results = await asyncio.gather(controller.start(factory), controller.start(factory))
        await controller.stop()
        return results

    results = asyncio.run(run())
    assert sorted(r.status for r in results) == ["busy", "started"]
    assert len(made) == 1


def test_start_never_awaits_under_the_state_lock(tmp_path) -> None:
    state = AppState()
    published: list[bool] = []
    controller, _ = _controller(state, published)
    engine = FakeEngine(tmp_path / "s1", lock=state.lock)

    async def run() -> None:
        await controller.start(lambda _s: engine)
        await controller.stop()

    asyncio.run(run())
    assert engine.lock_held_in_start == [False]  # the slow engine start runs outside the lock
    assert published and not any(published)  # and the state is published outside it


def test_start_refused_while_switching_and_failure_releases_starting() -> None:
    state = AppState()
    controller, _ = _controller(state)
    state.recording.switching = True
    assert asyncio.run(controller.start(lambda _s: FakeEngine())).status == "switching"
    assert state.recording.engine is None and state.recording.starting is False

    state.recording.switching = False

    def boom(_source: str) -> FakeEngine:
        raise RuntimeError("no microphone")

    result = asyncio.run(controller.start(boom))
    assert (result.status, result.reason) == ("failed", "RuntimeError: no microphone")
    assert state.recording.starting is False and state.recording.engine is None


def test_stopping_counts_and_a_failed_stop_still_releases(tmp_path) -> None:
    state = AppState()
    controller, queue = _controller(state)
    session = tmp_path / "s1"
    session.mkdir()
    slow = FakeEngine(session)
    slow.release.clear()
    state.recording.engine = slow
    seen: list[int] = []

    async def run() -> None:
        stopper = asyncio.create_task(controller.stop())
        for _ in range(100):
            await asyncio.sleep(0.01)
            if state.recording.stopping:
                break
        seen.append(state.recording.stopping)
        duplicate = asyncio.create_task(controller.stop())  # awaits the first and counts nothing
        await asyncio.sleep(0.05)
        seen.append(state.recording.stopping)
        slow.release.set()
        assert await duplicate == await stopper

    asyncio.run(run())
    assert seen == [1, 1]
    assert state.recording.stopping == 0
    assert queue.pending == 1  # the finished recording waits for transcription

    state.recording.engine = FakeEngine(session, stop_error=RuntimeError("wav write failed"))
    asyncio.run(controller.stop())
    assert state.recording.stopping == 0
    assert state.transcription.latest == {
        "session": None,
        "status": "failed",
        "reason": "RuntimeError: wav write failed",
    }


def test_queue_run_job_records_the_result_and_frees_the_job(tmp_path, monkeypatch) -> None:
    state = AppState()
    published: list[object] = []
    queue = TranscriptionQueue(state, published.append)
    session = tmp_path / "20261124-100000"
    session.mkdir()

    def fail(_dir: Path, _progress=None) -> Path:
        raise RuntimeError("model missing")

    monkeypatch.setattr(server_transcription, "transcribe_session_dir", fail)
    state.transcription.jobs.put((session, None))
    state.transcription.jobs.get_nowait()
    queue.run_job(session, None)
    assert state.transcription.latest == {
        "session": session.name,
        "status": "failed",
        "reason": "RuntimeError: model missing",
    }
    assert (session / "transcription-failed.txt").exists()
    assert queue.pending == 0 and len(published) == 2


def test_reset_keeps_the_lock_and_client_set_identity() -> None:
    state = get_state()
    lock, clients = state.lock, state.clients
    state.closing = True
    state.recording.stopping = 3
    reset_state_for_tests()
    assert get_state() is state and state.lock is lock and state.clients is clients
    assert state.closing is False and state.recording.stopping == 0


def test_hub_core_names_read_and_write_the_coach_state(monkeypatch) -> None:
    monkeypatch.setattr(hub_core, "get_active_monitor", lambda: None)
    monkeypatch.setattr(hub_core, "record_install_attribution", lambda **_kw: None)
    coach = get_state().coach
    assert hub_core.status_state() == "waiting_for_config" and hub_core.call_active() is False
    hub_core.apply_start_call({"preset_name": "sales"})
    assert coach.call_active is True and coach.config == {"preset_name": "sales"}
    assert hub_core.get_latest_config() == {"preset_name": "sales"}
    assert hub_core.status_state() == "call_active" and hub_core.call_active() is True
    hub_core.apply_end_call()
    assert coach.call_active is False and coach.config is None and hub_core.status_state() == "waiting_for_config"
    hub_core.apply_start_call(None)
    assert hub_core.get_latest_config() == {}
    hub_core.reset_config_state()
    assert (coach.config, coach.call_active) == (None, False)


def _ws_client(state: AppState, controller: RecordingController, starts: list[dict]) -> TestClient:
    async def handle_start(msg: dict) -> None:
        starts.append(msg)

    router = build_router(
        NotetakerState(
            dashboard_dir=REPO_ROOT / "dashboard",
            sessions_dir=lambda: REPO_ROOT / "data" / "sessions",
            port=lambda: 8780,
            state_message=lambda: {"type": "state", "phase": "idle"},
            model_downloader=lambda: None,
            can_reveal=lambda: False,
            feature_policy=lambda: None,
            app_state=state,
            controller=controller,
            handle_start=handle_start,
            handle_consent=handle_start,
        )
    )
    app = FastAPI()
    app.include_router(router)
    return TestClient(app, base_url=BASE, client=("127.0.0.1", 50000))


GOOD = {"origin": BASE}
EVIL = {"origin": "https://evil.example"}


def test_ws_sends_state_then_level_and_routes_actions() -> None:
    state = AppState()
    controller, _ = _controller(state)
    state.recording.engine = FakeEngine()
    starts: list[dict] = []
    with _ws_client(state, controller, starts).websocket_connect("/ws", headers=GOOD) as ws:
        assert ws.receive_json()["type"] == "state"
        assert ws.receive_json()["type"] == "level"
        assert len(state.clients) == 1
        ws.send_json({"action": "start", "mic": 2})
        ws.send_json({"action": "stop"})
        message = ws.receive_json()
        assert message["type"] == "stopped"
    assert starts == [{"action": "start", "mic": 2}]
    assert state.recording.engine is None and state.clients == set()


def test_ws_refuses_a_foreign_origin() -> None:
    state = AppState()
    controller, _ = _controller(state)
    with pytest.raises(WebSocketDisconnect) as info:
        with _ws_client(state, controller, []).websocket_connect("/ws", headers=EVIL):
            pass
    assert info.value.code == 1008
    assert state.clients == set()


def test_ws_refuses_actions_while_closing() -> None:
    state = AppState()
    controller, _ = _controller(state)
    state.closing = True
    starts: list[dict] = []
    with _ws_client(state, controller, starts).websocket_connect("/ws", headers=GOOD) as ws:
        ws.receive_json()
        ws.send_json({"action": "start"})
        assert ws.receive_json()["type"] == "error"
    assert starts == []
