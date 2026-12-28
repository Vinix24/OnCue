"""Live coach layer attach/detach on a running recording (plan een-server, P6a1)."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from oncue.audio.recorder_engine import RecorderEngine
from oncue.audio.recording_bus import FrameSubscription, RecordingBus
from oncue.core.config import AutoStopConfig, CallConfig
from oncue.server import orchestrator as orchestrator_mod
from oncue.server.coach import CoachController
from oncue.server.orchestrator import CallOrchestrator, LayerSession
from oncue.server.recording import ConsumerAudio, NoLiveRecordingError, RecordingController
from oncue.server.state import AppState
from oncue.server.transcription import TranscriptionQueue
from tests.test_recorder_engine import FakeStream, _stop_at

CHUNK = 1024
CONFIG = CallConfig(enable_detector=False, enable_reports=False)
AUTOSTOP = AutoStopConfig(silence_seconds=5.0, prospect_db=-50.0, self_db=-40.0)


def _frames(value: float, n: int) -> list[np.ndarray]:
    return [np.full(CHUNK, value, dtype=np.float32) for _ in range(n)]


class Calls:
    def __init__(self, engine: RecorderEngine) -> None:
        self.start = 0
        self.stop = 0
        engine.start = self._count("start")  # type: ignore[method-assign]
        engine.stop = self._count("stop")  # type: ignore[method-assign]

    def _count(self, name: str):
        def spy(*_args: Any, **_kwargs: Any) -> None:
            setattr(self, name, getattr(self, name) + 1)

        return spy


def _setup(tmp_path: Path, *, prospect: FakeStream | None = None, bus: RecordingBus | None = None):
    engine = RecorderEngine(
        out_dir=tmp_path,
        streams={"prospect": prospect or FakeStream([]), "self": FakeStream([])},
        bus=bus if bus is not None else RecordingBus(),
        flush_seconds=1.0,
        auto_stop=AUTOSTOP,
    )
    engine.start(run_loop=False)
    state = AppState()
    state.recording.engine = engine

    async def publish() -> None:
        return None

    recording = RecordingController(state, TranscriptionQueue(state, lambda _loop: None), publish)
    sessions: list[LayerSession] = []
    warnings: list[dict] = []

    async def run_layer(session: LayerSession) -> None:
        sessions.append(session)
        await session.stop_event.wait()

    async def publish_coaching(payload: dict) -> None:
        warnings.append(payload)

    coach = CoachController(state, recording, run_layer=run_layer, publish_coaching=publish_coaching)
    return engine, state, recording, coach, sessions, warnings


def _feed(engine: RecorderEngine, label: str, frames: list[np.ndarray]) -> None:
    dict(engine._streams)[label]._frames.extend(frames)


def _drain(sub: FrameSubscription) -> int:
    count = 0
    while sub.read_timed() is not None:
        count += 1
    return count


def test_on_off_on_never_touches_the_engine(tmp_path) -> None:
    engine, _state, _rec, coach, sessions, _ = _setup(tmp_path)
    t0 = engine._start_monotonic
    assert engine.add_marker(t0 + 0.1)
    calls = Calls(engine)
    wav = Path(engine.snapshot().directory) / "self.wav"
    sizes: list[int] = []
    t = 0.0

    def record_a_second() -> None:
        nonlocal t
        t += 1.1
        _feed(engine, "self", _frames(0.3, 18))
        engine.pump(t0 + t)
        sizes.append(os.path.getsize(wav))

    async def run() -> None:
        record_a_second()
        assert (await coach.attach(CONFIG, {})).ok
        record_a_second()
        assert await coach.detach(off_reason="manual")
        record_a_second()
        assert (await coach.attach(CONFIG, {})).ok
        record_a_second()
        assert await coach.detach(off_reason="manual")

    elapsed_before = engine.snapshot(t0 + 0.5).elapsed_s
    asyncio.run(run())
    assert engine.recording
    assert (calls.start, calls.stop) == (0, 0)
    assert sizes == sorted(sizes) and sizes[0] < sizes[-1]
    assert engine.markers == [100]
    assert engine.snapshot(t0 + 0.5).elapsed_s == elapsed_before
    assert len(sessions) == 2
    # The second attach got fresh subscriptions that start at the current offset.
    assert set(sessions[1].audio) == {"transcriber", "talk_time"}
    assert engine.bus._subscribers == []


def test_attached_consumers_hear_the_recording_from_now_on(tmp_path, monkeypatch) -> None:
    engine, _state, _rec, coach, sessions, warnings = _setup(tmp_path)
    t0 = engine._start_monotonic
    _feed(engine, "self", _frames(0.3, 3))
    engine.pump(t0 + 0.2)

    async def run() -> list[int]:
        result = await coach.attach(CONFIG, {})
        assert result.ok and result.missing == {} and warnings == []
        await asyncio.sleep(0)  # let the layer task take its session
        _feed(engine, "self", _frames(0.3, 2))
        engine.pump(t0 + 0.4)
        sub = sessions[0].audio["transcriber"].streams[0]
        offsets = [sub.read_timed().offset_ms, sub.read_timed().offset_ms]
        await coach.detach(off_reason="manual")
        return offsets

    assert asyncio.run(run()) == [192, 256]
    _stop_at(monkeypatch, engine, 0.4)


def test_detach_closes_only_that_consumers_subscriptions(tmp_path, monkeypatch) -> None:
    engine, _state, recording, coach, _sessions, _ = _setup(tmp_path)
    t0 = engine._start_monotonic
    transcriber = recording.attach_live("transcriber")
    talk_time = recording.attach_live("talk_time")
    transcriber.close()
    transcriber.close()  # idempotent
    _feed(engine, "self", _frames(0.3, 2))
    engine.pump(t0 + 0.2)
    assert _drain(transcriber.streams[0]) == 0
    assert _drain(talk_time.streams[0]) == 2

    async def run() -> None:
        assert (await coach.attach(CONFIG, {})).ok
        assert await coach.detach(off_reason="manual")

    asyncio.run(run())
    _feed(engine, "self", _frames(0.3, 2))
    engine.pump(t0 + 0.4)
    assert _drain(talk_time.streams[0]) == 2  # the layer's detach left this consumer alone
    _stop_at(monkeypatch, engine, 0.4)


def test_a_missing_prospect_stream_yields_an_audio_warning(tmp_path, monkeypatch) -> None:
    engine, _state, _rec, coach, sessions, warnings = _setup(tmp_path, prospect=FakeStream([], fail_start=True))

    async def run():
        result = await coach.attach(CONFIG, {})
        await asyncio.sleep(0)
        await coach.detach(off_reason="manual")
        return result

    result = asyncio.run(run())
    assert result.ok
    assert result.missing == {"prospect": "RuntimeError: no device"}
    assert warnings == [{"type": "audio_warning", "stream": "prospect", "message": "RuntimeError: no device"}]
    # Still subscribed: a recovered prospect track reaches the layer.
    assert sessions[0].audio["transcriber"].speakers == ("self", "prospect")
    _stop_at(monkeypatch, engine, 0.1)


def test_auto_stop_stays_off_for_the_rest_of_the_recording_after_detach(tmp_path, monkeypatch) -> None:
    engine, _state, _rec, coach, _sessions, _ = _setup(tmp_path)
    t0 = engine._start_monotonic
    _feed(engine, "self", _frames(0.5, 1))
    engine.pump(t0)

    def silence(start: int, end: int) -> None:
        for t in range(start, end):
            _feed(engine, "self", _frames(0.0, 1))
            engine.pump(t0 + float(t))

    async def run() -> None:
        assert (await coach.attach(CONFIG, {})).ok
        silence(1, 12)
        assert engine.auto_stop_s is None
        assert await coach.detach(off_reason="manual")
        silence(12, 30)
        assert engine.auto_stop_s is None  # plan 1.9: switching off does not re-arm it

    asyncio.run(run())
    _stop_at(monkeypatch, engine, 30.0)


def test_refusals_leave_nothing_behind(tmp_path, monkeypatch) -> None:
    engine, state, _rec, coach, sessions, _ = _setup(tmp_path)

    async def run() -> None:
        assert not await coach.detach(off_reason="manual")
        assert (await coach.attach(CONFIG, {})).ok
        assert (await coach.attach(CONFIG, {})).reason == "already_on"
        assert await coach.detach(off_reason="manual")
        state.recording.engine = None
        result = await coach.attach(CONFIG, {})
        assert (result.ok, result.reason) == (False, "no_recording")
        assert not coach.attached

    asyncio.run(run())
    assert len(sessions) == 1
    assert engine.bus._subscribers == []
    state.recording.engine = engine
    _stop_at(monkeypatch, engine, 0.1)


def test_attach_live_refuses_bad_labels_and_a_recording_without_a_bus(tmp_path, monkeypatch) -> None:
    engine, state, recording, _coach, _sessions, _ = _setup(tmp_path)
    for labels in [(), ("self", "self"), ("other",)]:
        with pytest.raises(ValueError):
            recording.attach_live("transcriber", labels)
    audio = recording.attach_live("transcriber", ("self",))
    assert (audio.consumer, audio.speakers, audio.missing) == ("transcriber", ("self",), {})
    audio.close()
    _stop_at(monkeypatch, engine, 0.1)

    no_bus = RecorderEngine(out_dir=tmp_path / "b", streams={"self": FakeStream([])})
    no_bus.start(run_loop=False)
    state.recording.engine = no_bus
    with pytest.raises(NoLiveRecordingError):
        recording.attach_live("transcriber")
    state.recording.engine = None
    with pytest.raises(NoLiveRecordingError):
        recording.attach_live("transcriber")
    _stop_at(monkeypatch, no_bus, 0.1)


def test_a_consumer_with_no_stream_at_all_refuses_the_attach(tmp_path, monkeypatch) -> None:
    engine = RecorderEngine(out_dir=tmp_path, streams={"other": FakeStream([])}, bus=RecordingBus())
    engine.start(run_loop=False)
    state = AppState()
    state.recording.engine = engine
    recording = RecordingController(state, TranscriptionQueue(state, lambda _loop: None), _no_publish)
    coach = CoachController(state, recording, run_layer=_never_runs)
    result = asyncio.run(coach.attach(CONFIG, {}))
    assert (result.ok, result.reason) == (False, "no_audio")
    assert engine.bus._subscribers == []
    _stop_at(monkeypatch, engine, 0.1)


async def _no_publish() -> None:
    return None


async def _never_runs(_session: LayerSession) -> None:
    raise AssertionError("the layer must not run")


def test_orchestrator_feeds_the_injected_subscriptions_and_stops_with_the_session(monkeypatch) -> None:
    bus = RecordingBus()
    heard: dict[str, list[str]] = {}

    def fake_main(name: str):
        async def main(*, stop_event: asyncio.Event, register_signals: bool, audio_streams, **_kw: Any) -> None:
            assert register_signals is False
            heard[name] = [s.label for s in audio_streams]
            await asyncio.Event().wait()  # runs until cancelled

        return main

    monkeypatch.setattr(orchestrator_mod, "talk_time_main", fake_main("talk_time"))
    monkeypatch.setattr(orchestrator_mod, "transcriber_main", fake_main("transcriber"))

    def audio(consumer: str) -> ConsumerAudio:
        subs = tuple(bus.subscribe(label, consumer=consumer) for label in ("self", "prospect"))
        return ConsumerAudio(consumer, subs, ("self", "prospect"), {})

    session = LayerSession(
        call_config=CONFIG,
        module_configs={"talk_time": None, "transcriber": None},
        audio={"talk_time": audio("talk_time"), "transcriber": audio("transcriber")},
    )

    async def run() -> None:
        task = asyncio.create_task(CallOrchestrator().run(session))
        while len(heard) < 2:
            await asyncio.sleep(0.01)
        session.stop_event.set()
        await asyncio.wait_for(task, timeout=5)

    asyncio.run(run())
    assert heard == {"talk_time": ["self", "prospect"], "transcriber": ["self", "prospect"]}
    assert session.crashed == set()


@pytest.mark.parametrize("failure", [RuntimeError("publish failed"), asyncio.CancelledError()])
def test_a_failed_or_cancelled_attach_restores_auto_stop_and_closes_subscriptions(
    tmp_path, monkeypatch, failure
) -> None:
    engine, _state, _rec, coach, sessions, _ = _setup(tmp_path, prospect=FakeStream([], fail_start=True))

    async def failing_publish(_payload: dict) -> None:
        raise failure

    coach._publish_coaching = failing_publish

    async def run() -> None:
        with pytest.raises(type(failure)):
            await coach.attach(CONFIG, {})
        assert not coach.attached
        assert sessions == []
        assert not await coach.detach(off_reason="manual")

    asyncio.run(run())
    assert engine.bus._subscribers == []
    t0 = engine._start_monotonic
    _feed(engine, "self", _frames(0.5, 1))
    engine.pump(t0)
    for t in range(1, 8):
        _feed(engine, "self", _frames(0.0, 1))
        engine.pump(t0 + float(t))
    assert engine.auto_stop_s == 5  # the auto-stop is armed again
    _stop_at(monkeypatch, engine, 8.0)


def test_a_missing_config_after_a_started_module_cancels_the_spawned_tasks(monkeypatch) -> None:
    async def talk_time(*, stop_event: asyncio.Event, **_kw: Any) -> None:
        await asyncio.Event().wait()

    monkeypatch.setattr(orchestrator_mod, "talk_time_main", talk_time)
    monkeypatch.setattr(orchestrator_mod, "transcriber_main", talk_time)
    bus = RecordingBus()

    def audio(consumer: str) -> ConsumerAudio:
        return ConsumerAudio(consumer, (bus.subscribe("self", consumer=consumer),), ("self",), {})

    session = LayerSession(
        call_config=CONFIG,
        module_configs={"talk_time": None},  # "transcriber" is missing
        audio={"talk_time": audio("talk_time"), "transcriber": audio("transcriber")},
    )

    async def run() -> list[str]:
        with pytest.raises(KeyError):
            await CallOrchestrator().run(session)
        # The talk_time task that was already spawned is cancelled and awaited, not left running.
        return [t.get_name() for t in asyncio.all_tasks() if t.get_name().startswith("layer-") and not t.done()]

    assert asyncio.run(run()) == []
