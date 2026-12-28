"""P6b follow-up: audio kept until the report read it, and the remaining gaps in the stop order."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from oncue.core.recording_library import PENDING_MARKER, RECORDING_MARKER, REPORT_PENDING_MARKER
from oncue.notetaker import recovery
from oncue.server import coach as coach_module
from oncue.server import transcription as transcription_module
from oncue.server.transcription import remove_audio_if_due
from oncue.websocket import hub_api
from tests.test_notetaker_router import _client, _session, _state
from tests.test_server_shutdown import REPORTS, SpyEngine, _coach, _controller


@pytest.fixture
def removals(monkeypatch) -> list[Path]:
    """Keep audio off; every removal the module asks for lands in the list."""
    calls: list[Path] = []
    monkeypatch.setattr(transcription_module, "keep_audio", lambda: False)
    monkeypatch.setattr(transcription_module, "remove_notetaker_audio", lambda d: calls.append(d) or True)
    return calls


def _transcribed(session: Path) -> None:
    """What the transcription worker does when it is done: the transcript, then the pending marker goes."""
    (session / "transcript.md").write_text("t")
    (session / PENDING_MARKER).unlink(missing_ok=True)


def test_audio_is_removed_by_the_report_when_transcription_finished_first(tmp_path, removals) -> None:
    controller, _engine, _jobs, _order, session = _controller(tmp_path)
    inner = controller.finish_session

    async def report_phase(directory: Path) -> None:
        assert (directory / REPORT_PENDING_MARKER).exists()
        _transcribed(directory)
        remove_audio_if_due(directory)  # the worker's last step: skipped, the report still reads
        assert removals == []
        await inner(directory)

    controller.finish_session = report_phase
    asyncio.run(controller.finalize())
    assert removals == [session] and not (session / REPORT_PENDING_MARKER).exists()


def test_audio_is_removed_by_transcription_when_the_report_finished_first(tmp_path, removals) -> None:
    controller, _engine, _jobs, _order, session = _controller(tmp_path)
    asyncio.run(controller.finalize())
    assert removals == [] and not (session / REPORT_PENDING_MARKER).exists()  # no transcript yet
    _transcribed(session)
    remove_audio_if_due(session)
    assert removals == [session]


def test_a_recording_without_the_layer_writes_no_marker_and_behaves_as_before(tmp_path, removals) -> None:
    controller, _engine, _jobs, _order, session = _controller(tmp_path)
    seen: list[bool] = []

    async def no_layer(directory: Path) -> None:
        seen.append((directory / REPORT_PENDING_MARKER).exists())

    controller.finish_session = None
    asyncio.run(controller.finalize())
    assert seen == [] and not (session / REPORT_PENDING_MARKER).exists()
    _transcribed(session)
    remove_audio_if_due(session)
    assert removals == [session]


def test_recording_marker_stays_when_the_pending_marker_could_not_be_written(tmp_path) -> None:
    controller, _engine, _jobs, _order, session = _controller(tmp_path)
    controller._transcription = SimpleNamespace(enqueue=lambda _d, _loop: None)  # write_marker swallowed an OSError
    assert asyncio.run(controller.finalize()).ok
    assert (session / RECORDING_MARKER).exists() and not (session / PENDING_MARKER).exists()


def _finished_folder(tmp_path: Path, owner_pid: int) -> Path:
    folder = tmp_path / "20261124-100000-abcdef"
    folder.mkdir()
    (folder / "metadata.json").write_text("{}")
    (folder / RECORDING_MARKER).write_text(json.dumps({"pid": owner_pid}))
    return folder


def test_recovery_keeps_recording_marker_when_enqueue_wrote_no_pending_marker(tmp_path) -> None:
    folder = _finished_folder(tmp_path, 2**22 + 1)
    queued: list[Path] = []
    recovery.recover_sessions(tmp_path, lambda d, _loop: queued.append(d), None)
    assert queued == [folder] and (folder / RECORDING_MARKER).exists()


def test_recovery_skips_a_recording_another_live_process_is_finalising(tmp_path) -> None:
    folder = _finished_folder(tmp_path, os.getppid())
    queued: list[Path] = []
    recovery.recover_sessions(tmp_path, lambda d, _loop: queued.append(d), None)
    assert queued == [] and (folder / RECORDING_MARKER).exists()


def test_recovery_queues_a_recording_whose_owner_is_gone(tmp_path) -> None:
    gone = subprocess.run([sys.executable, "-c", "import os; print(os.getpid())"], capture_output=True, text=True)
    folder = _finished_folder(tmp_path, int(gone.stdout))
    queued: list[Path] = []

    def enqueue(d: Path, _loop) -> None:
        queued.append(d)
        (d / PENDING_MARKER).touch()

    recovery.recover_sessions(tmp_path, enqueue, None)
    assert queued == [folder] and not (folder / RECORDING_MARKER).exists()


def test_shutdown_awaits_every_running_finalisation(tmp_path) -> None:
    controller, _engine, _jobs, _order, first = _controller(tmp_path)
    second = tmp_path / "20261124-110000-abcdef"
    second.mkdir()
    (second / RECORDING_MARKER).touch()
    gate = asyncio.Event()
    finished: list[str] = []

    async def finish(directory: Path) -> None:
        if directory == first:
            await gate.wait()
        finished.append(directory.name)

    controller.finish_session = finish
    controller._transcription = SimpleNamespace(enqueue=lambda d, _loop: (d / PENDING_MARKER).touch())

    async def run() -> None:
        stop_first = asyncio.create_task(controller.finalize())
        await asyncio.sleep(0.05)
        controller._state.recording.engine = SpyEngine(second, [], None)
        assert (await controller.finalize()).ok  # the latest one is done, the first is still in its report phase
        waiting = asyncio.create_task(controller.wait_finalized())
        await asyncio.sleep(0.05)
        assert not waiting.done() and finished == [second.name]
        gate.set()
        await asyncio.wait_for(waiting, 2)
        assert (await stop_first).ok

    asyncio.run(run())
    assert finished == [second.name, first.name]


def test_deleting_another_recording_works_during_a_report_phase(tmp_path) -> None:
    state = _state(tmp_path)
    client = _client(state)
    _session(tmp_path, "20261101-100000")
    _session(tmp_path, "20261102-100000")
    state.app_state.recording.stopping = 1
    state.app_state.recording.finalizing.add("20261102-100000")
    assert client.post("/api/sessions/20261102-100000/trash").status_code == 409  # the one being finalised
    assert client.post("/api/sessions/20261101-100000/trash").status_code == 200


def test_the_controller_marks_its_recording_as_finalising_until_the_report_phase_ends(tmp_path) -> None:
    controller, _engine, _jobs, _order, session = _controller(tmp_path)
    during: list[set[str]] = []

    async def finish(_directory: Path) -> None:
        during.append(set(controller._state.recording.finalizing))

    controller.finish_session = finish
    asyncio.run(controller.finalize())
    assert during == [{session.name}] and controller._state.recording.finalizing == set()


def test_end_call_finalizes_through_the_one_servers_controller(monkeypatch) -> None:
    calls: list[str] = []

    async def finalize() -> None:
        calls.append("finalize")

    app = FastAPI()
    app.include_router(hub_api.router)
    app.dependency_overrides[hub_api.require_token] = lambda: None
    monkeypatch.setattr(hub_api.hub_core, "apply_end_call", lambda: calls.append("apply_end_call"))

    async def no_broadcast(*_a, **_k) -> None:
        return None

    monkeypatch.setattr(hub_api.hub_core, "broadcast", no_broadcast)
    app.state.runtime = SimpleNamespace(controller=SimpleNamespace(finalize=finalize))
    assert TestClient(app).post("/api/end-call").status_code == 200
    assert calls == ["finalize", "apply_end_call"]
    del app.state.runtime  # the old hub keeps its behaviour
    calls.clear()
    assert TestClient(app).post("/api/end-call").status_code == 200
    assert calls == ["apply_end_call"]


def test_a_tracker_that_does_not_stop_in_time_is_cancelled_before_the_lock_is_released(tmp_path, monkeypatch) -> None:
    state, coach, _reports, _gate = _coach(tmp_path)
    monkeypatch.setenv("REPORT_LLM_TIMEOUT_MS", "100")
    monkeypatch.setattr(coach_module, "TRACKER_STOP_GRACE_S", 1.0)
    tasks: list[asyncio.Task] = []

    async def stuck_tracker(_session, stop: asyncio.Event, _dir: Path, _spans: list, _ended: asyncio.Event) -> None:
        tasks.append(asyncio.current_task())  # type: ignore[arg-type]
        await stop.wait()
        await asyncio.sleep(60)  # never sets ``ended``: still consuming hub events

    coach._run_report = stuck_tracker
    session_dir = Path(state.recording.engine.snapshot().directory)

    async def run() -> None:
        assert (await coach.attach(REPORTS, {})).ok
        await asyncio.sleep(0)
        await coach.finish_session(session_dir)
        assert tasks[0].done() and not coach._lock.locked()

    asyncio.run(run())


def test_a_late_report_keeps_the_marker_the_audio_and_the_trash_guard_until_it_is_done(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, removals: list[Path]
) -> None:
    monkeypatch.setenv("REPORT_LLM_TIMEOUT_MS", "50")
    _state, coach, _reports, gate = _coach(tmp_path)
    controller, _e, _jobs, _order, session = _controller(tmp_path, coach)

    async def run() -> None:
        gate.clear()
        assert (await coach.attach(REPORTS, {})).ok
        assert (await controller.finalize()).ok  # the report outlives its bound
        _transcribed(session)
        remove_audio_if_due(session)  # the transcription worker finishes while the report still reads
        assert removals == [] and (session / REPORT_PENDING_MARKER).exists()
        assert session.name in controller._state.recording.finalizing  # trash answers 409
        gate.set()
        await asyncio.gather(*coach._late, return_exceptions=True)
        await asyncio.sleep(0)

    asyncio.run(run())
    assert removals == [session] and not (session / REPORT_PENDING_MARKER).exists()
    assert controller._state.recording.finalizing == set()


def test_recovery_queues_a_finished_folder_on_windows_whatever_the_stored_pid(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(recovery.sys, "platform", "win32")
    folder = _finished_folder(tmp_path, os.getppid())
    queued: list[Path] = []
    recovery.recover_sessions(tmp_path, lambda d, _loop: queued.append(d), None)
    assert queued == [folder]


def test_recovery_queues_a_live_foreign_owner_once_its_metadata_is_old(tmp_path) -> None:
    folder = _finished_folder(tmp_path, os.getppid())
    old = folder.joinpath("metadata.json").stat().st_mtime - recovery.FINALISING_GRACE_S - 60
    os.utime(folder / "metadata.json", (old, old))
    queued: list[Path] = []
    recovery.recover_sessions(tmp_path, lambda d, _loop: queued.append(d), None)
    assert queued == [folder]


def test_rebuilt_folder_keeps_recording_marker_when_the_pending_marker_could_not_be_written(tmp_path) -> None:
    folder = tmp_path / "20261124-110000-abcdef"
    folder.mkdir()
    (folder / RECORDING_MARKER).write_text("{}")
    queued: list[Path] = []
    rebuilt = []
    original = recovery.recover_metadata
    recovery.recover_metadata = lambda d, w: rebuilt.append(d)  # type: ignore[assignment]
    (folder / "mic.wav").write_bytes(b"x")
    old = folder.joinpath("mic.wav").stat().st_mtime - 600
    os.utime(folder / "mic.wav", (old, old))
    try:
        recovery.recover_sessions(tmp_path, lambda d, _loop: queued.append(d), None)  # enqueue writes no marker
    finally:
        recovery.recover_metadata = original
    assert queued == [folder] and (folder / RECORDING_MARKER).exists()


def test_recovery_clears_every_report_pending_marker_before_it_queues(tmp_path) -> None:
    for name in ("20261124-120000-aaaaaa", "20261124-120001-bbbbbb"):
        folder = tmp_path / name
        folder.mkdir()
        (folder / REPORT_PENDING_MARKER).touch()
    recovery.recover_sessions(tmp_path, lambda *_a: None, None)
    assert not list(tmp_path.glob(f"*/{REPORT_PENDING_MARKER}"))
