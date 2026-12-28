"""One finalisation order and one report per recording (plan een-server 1.7, P6b)."""

from __future__ import annotations

import asyncio
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from oncue.core.config import CallConfig
from oncue.core.recording_library import PENDING_MARKER, RECORDING_MARKER
from oncue.modules.reports import __main__ as reports_main
from oncue.modules.reports.session import SessionData as TrackerSessionData
from oncue.server.recording import RecordingController, StopResult
from oncue.server.state import AppState
from tests.test_coach_layer import _setup

REPORTS = CallConfig(enable_detector=False, enable_reports=True)


class SpyEngine:
    def __init__(self, session: Path, order: list[str], error: Exception | None) -> None:
        self.session, self.order, self.stops, self.error, self.release = session, order, 0, error, threading.Event()
        self.release.set()

    def snapshot(self) -> SimpleNamespace:
        return SimpleNamespace(directory=str(self.session))

    def stop(self) -> Path:
        self.release.wait(timeout=5)
        if self.error is not None:
            raise self.error
        self.stops += 1
        self.order.append("engine.stop")
        (self.session / "metadata.json").write_text('{"duration_ms": 9000}')
        return self.session


def _controller(tmp_path: Path, coach=None, error: Exception | None = None):
    """A recording of the coach's engine folder when ``coach`` is given, else of its own folder."""
    order: list[str] = []
    jobs: list[Path] = []
    own = tmp_path / "20261124-100000-abcdef"
    session = Path(coach._state.recording.engine.snapshot().directory) if coach else own
    session.mkdir(exist_ok=True)
    (session / RECORDING_MARKER).touch()

    def enqueue(session_dir: Path, _loop) -> None:
        (session_dir / PENDING_MARKER).touch()
        order.append(f"enqueue recording={(session_dir / RECORDING_MARKER).exists()}")
        jobs.append(session_dir)

    async def publish() -> None:
        order.append("publish")

    async def spy_finish(session_dir: Path) -> None:
        on_disk = (session_dir / RECORDING_MARKER).exists(), (session_dir / PENDING_MARKER).exists()
        order.append(f"finish_session recording,pending={on_disk}")
        if coach is not None:
            return await coach.finish_session(session_dir)

    state = AppState()
    engine = state.recording.engine = SpyEngine(session, order, error)
    controller = RecordingController(state, SimpleNamespace(enqueue=enqueue), publish)  # type: ignore[arg-type]
    controller.finish_session = spy_finish
    return controller, engine, jobs, order, session


def _coach(tmp_path: Path, fail: Exception | None = None):
    """A coach whose report notes (folder, spans), waits for its stop and ``gate``, writes report.md, may fail."""
    _engine, state, _recording, coach, _sessions, _w = _setup(tmp_path)
    reports: list[tuple[Path, list]] = []
    gate = asyncio.Event()
    gate.set()

    async def run_report(_session, stop: asyncio.Event, session_dir: Path, spans: list, ended: asyncio.Event) -> None:
        reports.append((session_dir, spans))
        await stop.wait()
        ended.set()
        await gate.wait()
        (session_dir / "report.md").write_text("report")
        if fail is not None:
            raise fail

    coach._run_report = run_report
    return state, coach, reports, gate


def test_finalize_runs_the_five_steps_in_order(tmp_path: Path) -> None:
    controller, _engine, _jobs, order, session = _controller(tmp_path)
    assert asyncio.run(controller.finalize()) == StopResult(True, session_dir=session)
    assert order == [
        "engine.stop",
        "enqueue recording=True",  # 2. the pending marker exists before .recording goes
        "finish_session recording,pending=(False, True)",  # 3. then .recording is gone
        "publish",
    ]


def test_two_concurrent_finalisations_stop_once_and_share_the_result(tmp_path: Path) -> None:
    controller, engine, _jobs, order, _session = _controller(tmp_path)
    engine.release.clear()

    async def run() -> list[StopResult]:
        first = asyncio.create_task(controller.finalize())
        await asyncio.sleep(0.05)
        second = asyncio.create_task(controller.stop())
        await asyncio.sleep(0.05)
        assert controller._state.recording.stopping == 1
        engine.release.set()
        return await asyncio.gather(first, second)

    first, second = asyncio.run(run())
    assert first == second and first.ok
    assert engine.stops == 1 and sum(step.startswith("finish_session") for step in order) == 1
    assert asyncio.run(controller.stop()) == StopResult(False, "not_recording")


def test_three_toggles_make_one_report_with_three_spans(tmp_path: Path) -> None:
    state, coach, reports, _gate = _coach(tmp_path)
    session_dir = Path(state.recording.engine.snapshot().directory)

    async def run() -> None:
        for _ in range(3):
            assert (await coach.attach(REPORTS, {})).ok
            await asyncio.sleep(0)
            assert await coach.detach(off_reason="manual")
        report = coach._reports[session_dir]
        assert not report.task.done()  # coach/off keeps the report
        await coach.finish_session(session_dir)
        assert report.task.done() and coach._reports == {}

    asyncio.run(run())
    assert len(reports) == 1 and reports[0][0] == session_dir
    assert len(reports[0][1]) == 3 and all(span["to_ms"] is not None for span in reports[0][1])


def test_a_slow_report_is_logged_leaves_the_marker_still_writes_its_file_and_logs_a_late_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("REPORT_LLM_TIMEOUT_MS", "50")
    _state, coach, _reports, gate = _coach(tmp_path, fail=OSError("disk full"))
    controller, _e, jobs, _order, session = _controller(tmp_path, coach)

    async def run() -> StopResult:
        gate.clear()
        assert (await coach.attach(REPORTS, {})).ok  # still on at the stop: finish_session switches it off
        result = await controller.finalize()
        assert not (session / "report.md").exists()
        gate.set()  # the report outlives the stop's bound and is not cancelled by it
        await asyncio.gather(*coach._late, return_exceptions=True)
        return result

    assert asyncio.run(run()).ok
    assert jobs == [session] and (session / PENDING_MARKER).exists()
    assert "did not finish within" in caplog.text and (session / "report.md").read_text() == "report"
    assert "OSError: disk full" in caplog.text  # failed after the bound: still one log line
    assert not coach.attached and coach._reports == {}


def test_a_recording_attached_during_the_previous_finalisation_keeps_its_own_report(tmp_path: Path) -> None:
    for name in ("a", "b"):
        (tmp_path / name).mkdir()
    state, coach, reports, _gate = _coach(tmp_path / "a")
    engine_b = _setup(tmp_path / "b")[0]
    controller, *_rest, session_a = _controller(tmp_path, coach)
    layer_stopping, layer_gate = asyncio.Event(), asyncio.Event()

    async def slow_layer(session) -> None:  # a layer takes a moment to switch off
        await session.stop_event.wait()
        layer_stopping.set()
        await layer_gate.wait()

    async def run() -> None:
        coach._run_layer = slow_layer
        assert (await coach.attach(REPORTS, {})).ok
        finishing = asyncio.create_task(controller.finalize())
        await layer_stopping.wait()  # A's finalisation is switching A's layer off
        state.recording.engine = engine_b  # B starts and asks for the coach
        attach_b = asyncio.create_task(coach.attach(REPORTS, {}))
        await asyncio.sleep(0)
        layer_gate.set()
        assert (await finishing).ok and (await attach_b).ok

    asyncio.run(run())
    session_b = Path(engine_b.snapshot().directory)
    assert [folder for folder, _spans in reports] == [session_a, session_b]
    assert len(reports[0][1]) == 1 and reports[0][1][0]["to_ms"] is not None
    assert reports[1][1] == [{"from_ms": reports[1][1][0]["from_ms"], "to_ms": None}]
    assert coach.attached and coach._session.session_id == session_b.name and set(coach._reports) == {session_b}


def test_an_event_of_the_next_recording_never_reaches_the_previous_report(tmp_path: Path) -> None:
    for name in ("a", "b"):
        (tmp_path / name).mkdir()
    state, coach, _reports, _gate = _coach(tmp_path / "a")
    engine_b = _setup(tmp_path / "b")[0]
    controller, *_rest, _session_a = _controller(tmp_path, coach)
    hub: list[list[str]] = []  # what each report's tracker heard on the shared channel, while it listens
    listening, a_stopping = hub[:], asyncio.Event()

    async def report(_session, stop, _dir, _spans, ended) -> None:
        hub.append(heard := [])
        listening.append(heard)
        await stop.wait()
        a_stopping.set()
        await asyncio.sleep(0.05)  # the tracker takes a moment to leave the hub
        listening.remove(heard)
        ended.set()

    async def layer(session) -> None:  # publishes one event on the shared channel
        for heard in listening:
            heard.append(session.session_id)
        await session.stop_event.wait()

    async def run() -> None:
        coach._run_report, coach._run_layer = report, layer
        assert (await coach.attach(REPORTS, {})).ok
        await asyncio.sleep(0)
        finishing = asyncio.create_task(controller.finalize())
        await a_stopping.wait()  # A's tracker is shutting down
        state.recording.engine = engine_b
        assert (await coach.attach(REPORTS, {})).ok
        await asyncio.sleep(0)
        assert (await finishing).ok

    asyncio.run(run())
    assert Path(engine_b.snapshot().directory).name not in hub[0]


def test_a_failed_engine_stop_still_ends_the_layer_and_the_report(tmp_path: Path) -> None:
    _state, coach, _reports, _gate = _coach(tmp_path)
    controller, *_rest, session = _controller(tmp_path, coach, error=OSError("disk full"))

    async def run() -> StopResult:
        assert (await coach.attach(REPORTS, {})).ok
        report, result = coach._reports[session], await controller.finalize()
        assert report.task.done()
        return result

    assert asyncio.run(run()) == StopResult(False, "OSError: disk full")
    assert not coach.attached and coach._reports == {} and (session / "report.md").exists()


@pytest.mark.parametrize(
    ("heard", "mode", "batched"),
    [
        ([("self", 0), ("self", 1)], "coached_spans", []),
        ([("self", 0)], "full-recording-fallback", [("self.wav", 1), ("prospect.wav", 1)]),
        ([("prospect", 0)], "full-recording-fallback", [("self.wav", 2), ("prospect.wav", 1)]),
    ],
)
def test_coverage_names_the_spans_and_falls_back_for_an_empty_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, heard, mode, batched
) -> None:
    for name in ("self.wav", "prospect.wav"):
        (tmp_path / name).write_bytes(b"")
    calls: list[tuple[str, int]] = []

    async def batch(wav: Path, spans: list, speaker: str) -> list[dict]:
        calls.append((wav.name, len(spans)))
        return [{"speaker": speaker, "text": "from the wav", "start_ms": 5000, "end_ms": 6000}]

    monkeypatch.setattr(reports_main, "_batch_transcribe_self_wav", batch)
    spans = [{"from_ms": 0, "to_ms": 4000}, {"from_ms": 5000, "to_ms": 9000}]
    lines = [{"speaker": speaker, "text": "hi", "span": index} for speaker, index in heard]
    lists = ("context_docs", "pain_points", "talk_time_snapshots", "phase_transitions", "coaching_alerts", "summaries")
    tracker = TrackerSessionData(
        "s", "2026-11-24T10:00:00+00:00", None, None, None, transcript=lines, **{k: [] for k in lists}
    )
    session, coverage = asyncio.run(reports_main._cover_spans(tracker, tmp_path, spans))
    assert (coverage, calls) == ({"mode": mode, "spans": spans}, batched)
    assert len(session.transcript) == len(lines) + len(batched)
