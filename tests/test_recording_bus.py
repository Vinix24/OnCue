"""Recording bus and the engine tap (plan een-server, section 1.4 and P1)."""

from __future__ import annotations

import hashlib
import json
import os
import time

import numpy as np
import pytest

from oncue.audio import recorder_engine
from oncue.audio.recorder_engine import RecorderEngine
from oncue.audio.recording_bus import FrameSubscription, RecordingBus, TimedFrame
from oncue.core.config import AutoStopConfig
from tests.test_recorder_engine import FakeStream, _chunks, _stop_at

CHUNK = 1024

#: sha256 of the WAVs that ``_scenario`` produces, measured on the engine before the bus existed.
GOLDEN_WAV_SHA256 = {
    "prospect": "cb613ad74334bd43c4ba79bb5ab9594ece1e9fdd62e4b3a029446f9b4add3eaf",
    "self": "4f7b502c6a10a0ec74d2b6b88d24140254097ba963147603f88c4cf791095d86",
}


def _frame(value: float, n: int = CHUNK) -> np.ndarray:
    return np.full(n, value, dtype=np.float32)


def _drain(sub: FrameSubscription) -> list[TimedFrame]:
    out = []
    while (frame := sub.read_timed()) is not None:
        out.append(frame)
    return out


# --- the bus on its own ---------------------------------------------------------------


def test_frames_arrive_in_order_with_their_offsets() -> None:
    bus = RecordingBus()
    sub = bus.subscribe("self", consumer="transcriber")
    for i in range(5):
        bus.publish("self", _frame(float(i)), i * 64)
    got = _drain(sub)
    assert [f.offset_ms for f in got] == [0, 64, 128, 192, 256]
    assert [float(f.data[0]) for f in got] == [0.0, 1.0, 2.0, 3.0, 4.0]
    assert sub.dropped_frames == 0
    assert sub.read() is None


def test_read_returns_the_audio_only() -> None:
    bus = RecordingBus()
    sub = bus.subscribe("self", consumer="talk_time")
    bus.publish("self", _frame(0.25), 10)
    data = sub.read()
    assert isinstance(data, np.ndarray) and float(data[0]) == 0.25


def test_a_full_queue_drops_its_oldest_frame_and_counts_it() -> None:
    bus = RecordingBus(queue_frames=3)
    sub = bus.subscribe("prospect", consumer="transcriber")
    for i in range(7):
        bus.publish("prospect", _frame(float(i)), i)
    assert [f.offset_ms for f in _drain(sub)] == [4, 5, 6]
    assert sub.dropped_frames == 4


def test_two_subscriptions_each_see_every_frame_and_stop_independently() -> None:
    bus = RecordingBus(queue_frames=2)
    transcriber = bus.subscribe("self", consumer="transcriber")
    talk_time = bus.subscribe("self", consumer="talk_time")
    for i in range(2):
        bus.publish("self", _frame(0.1), i)
    assert [f.offset_ms for f in _drain(transcriber)] == [0, 1]
    # talk_time did not read: its queue is full, the transcriber's is not.
    bus.publish("self", _frame(0.1), 2)
    assert [f.offset_ms for f in _drain(transcriber)] == [2]
    assert transcriber.dropped_frames == 0
    assert [f.offset_ms for f in _drain(talk_time)] == [1, 2]
    assert talk_time.dropped_frames == 1

    transcriber.stop()
    transcriber.stop()  # idempotent
    bus.publish("self", _frame(0.1), 3)
    assert transcriber.read_timed() is None
    assert [f.offset_ms for f in _drain(talk_time)] == [3]


def test_a_subscription_only_receives_its_own_label() -> None:
    bus = RecordingBus()
    mic = bus.subscribe("self", consumer="transcriber")
    bus.publish("prospect", _frame(0.1), 0)
    assert mic.read_timed() is None


def test_a_consumer_cannot_change_the_published_audio() -> None:
    bus = RecordingBus()
    sub = bus.subscribe("self", consumer="transcriber")
    original = _frame(0.5)
    bus.publish("self", original, 0)
    got = sub.read()
    with pytest.raises(ValueError):
        got[0] = 0.0
    assert float(original[0]) == 0.5


def test_publish_never_blocks_on_a_subscription_nobody_reads() -> None:
    bus = RecordingBus(queue_frames=1)
    sub = bus.subscribe("self", consumer="stalled")
    frame = _frame(0.1)
    began = time.perf_counter()
    for i in range(20000):
        bus.publish("self", frame, i)
    assert time.perf_counter() - began < 5.0
    assert sub.dropped_frames == 19999


def test_start_is_a_noop_and_the_subscription_is_an_audio_stream() -> None:
    from oncue.audio.capture import AudioStream

    bus = RecordingBus()
    sub: AudioStream = bus.subscribe("self", consumer="transcriber")
    sub.start()
    bus.publish("self", _frame(0.1), 0)
    assert sub.read() is not None


def test_closed_bus_refuses_subscribers_and_drops_publishes() -> None:
    bus = RecordingBus()
    sub = bus.subscribe("self", consumer="transcriber")
    bus.close()
    bus.publish("self", _frame(0.1), 0)
    assert sub.read_timed() is None
    with pytest.raises(RuntimeError):
        bus.subscribe("self", consumer="talk_time")


@pytest.mark.parametrize(("label", "consumer"), [("", "transcriber"), ("self", "")])
def test_subscribe_needs_a_label_and_a_consumer(label: str, consumer: str) -> None:
    with pytest.raises(ValueError):
        RecordingBus().subscribe(label, consumer=consumer)


def test_queue_size_must_be_positive() -> None:
    with pytest.raises(ValueError):
        RecordingBus(queue_frames=0)


# --- the engine tap -------------------------------------------------------------------


def _engine(tmp_path, bus: RecordingBus | None = None, **kwargs) -> RecorderEngine:
    engine = RecorderEngine(
        out_dir=tmp_path,
        streams={"prospect": FakeStream([]), "self": FakeStream([])},
        bus=bus,
        **kwargs,
    )
    engine.start(run_loop=False)
    return engine


def _feed(engine: RecorderEngine, label: str, frames: list[np.ndarray]) -> None:
    dict(engine._streams)[label]._frames.extend(frames)


def test_engine_publishes_each_frame_with_its_recording_offset(tmp_path, monkeypatch) -> None:
    bus = RecordingBus()
    mic = bus.subscribe("self", consumer="transcriber")
    system = bus.subscribe("prospect", consumer="transcriber")
    engine = _engine(tmp_path, bus)
    t0 = engine._start_monotonic
    _feed(engine, "self", [_frame(0.1), _frame(0.2), _frame(0.3)])
    _feed(engine, "prospect", [_frame(0.4)])
    engine.pump(t0 + 0.2)
    _stop_at(monkeypatch, engine, 0.2)
    got = _drain(mic)
    assert [f.offset_ms for f in got] == [0, 64, 128]  # 1024 samples at 16 kHz = 64 ms
    assert [round(float(f.data[0]), 1) for f in got] == [0.1, 0.2, 0.3]
    assert [f.offset_ms for f in _drain(system)] == [0]


def test_engine_does_not_publish_while_paused_and_offsets_skip_the_pause(tmp_path, monkeypatch) -> None:
    bus = RecordingBus()
    sub = bus.subscribe("self", consumer="talk_time")
    engine = _engine(tmp_path, bus)
    t0 = engine._start_monotonic
    _feed(engine, "self", _chunks(2))
    assert engine.pause(t0 + 0.2)
    _feed(engine, "self", [_frame(0.9) for _ in range(5)])
    engine.pump(t0 + 1.0)
    assert engine.resume(t0 + 2.0)
    _feed(engine, "self", _chunks(1))
    engine.pump(t0 + 2.1)
    _stop_at(monkeypatch, engine, 0.3)
    got = _drain(sub)
    assert [f.offset_ms for f in got] == [0, 64, 128]
    assert all(round(float(f.data[0]), 1) == 0.1 for f in got)


def test_a_late_subscription_starts_at_the_current_offset(tmp_path, monkeypatch) -> None:
    bus = RecordingBus()
    engine = _engine(tmp_path, bus)
    t0 = engine._start_monotonic
    _feed(engine, "self", _chunks(3))
    engine.pump(t0 + 0.2)
    late = bus.subscribe("self", consumer="transcriber")
    _feed(engine, "self", _chunks(2))
    engine.pump(t0 + 0.4)
    _stop_at(monkeypatch, engine, 0.4)
    assert [f.offset_ms for f in _drain(late)] == [192, 256]


def test_a_full_subscription_does_not_slow_the_pump(tmp_path, monkeypatch) -> None:
    bus = RecordingBus(queue_frames=1)
    stalled = bus.subscribe("self", consumer="stalled")
    engine = _engine(tmp_path, bus)
    t0 = engine._start_monotonic
    n = 3000
    _feed(engine, "self", [_frame(0.1) for _ in range(n)])
    began = time.perf_counter()
    engine.pump(t0 + 1.0)
    assert time.perf_counter() - began < 10.0
    assert stalled.dropped_frames == n - 1
    directory = _stop_at(monkeypatch, engine, n * CHUNK / 16000)
    assert (directory / "self.wav").stat().st_size == 44 + n * CHUNK * 2  # every frame still written


def _scenario(tmp_path, monkeypatch, bus: RecordingBus | None) -> dict[str, str]:
    """A fixed recording: seeded noise on both tracks, one pause, end padding on the short track."""
    rng = np.random.default_rng(20261124)
    engine = _engine(tmp_path, bus)
    t0 = engine._start_monotonic

    def noise(n: int) -> list[np.ndarray]:
        return [rng.uniform(-0.5, 0.5, CHUNK).astype(np.float32) for _ in range(n)]

    _feed(engine, "prospect", noise(20))
    _feed(engine, "self", noise(12))
    engine.pump(t0 + 1.3)
    assert engine.pause(t0 + 1.3)
    _feed(engine, "self", noise(4))
    engine.pump(t0 + 2.0)
    assert engine.resume(t0 + 3.0)
    _feed(engine, "prospect", noise(10))
    _feed(engine, "self", noise(6))
    engine.pump(t0 + 3.6)
    directory = _stop_at(monkeypatch, engine, 3.0)
    return {label: hashlib.sha256((directory / f"{label}.wav").read_bytes()).hexdigest() for label in GOLDEN_WAV_SHA256}


def test_engine_without_a_bus_writes_the_same_wav_as_before(tmp_path, monkeypatch) -> None:
    assert _scenario(tmp_path, monkeypatch, None) == GOLDEN_WAV_SHA256


def test_engine_with_a_bus_writes_the_same_wav(tmp_path, monkeypatch) -> None:
    bus = RecordingBus(queue_frames=2)
    bus.subscribe("self", consumer="transcriber")
    bus.subscribe("prospect", consumer="talk_time")
    assert _scenario(tmp_path, monkeypatch, bus) == GOLDEN_WAV_SHA256


# --- auto-stop switch -----------------------------------------------------------------

_AUTOSTOP = AutoStopConfig(silence_seconds=5.0, prospect_db=-50.0, self_db=-40.0)


def _silence_run(engine: RecorderEngine) -> None:
    t0 = engine._start_monotonic
    _feed(engine, "self", [_frame(0.5)])
    engine.pump(t0)
    for t in range(1, 12):
        _feed(engine, "self", [_frame(0.0)])
        engine.pump(t0 + float(t))


def test_auto_stop_fires_by_default(tmp_path) -> None:
    engine = _engine(tmp_path, auto_stop=_AUTOSTOP)
    _silence_run(engine)
    assert engine.auto_stop_s == 5


def test_set_auto_stop_enabled_false_switches_it_off_for_this_recording(tmp_path, monkeypatch) -> None:
    engine = _engine(tmp_path, auto_stop=_AUTOSTOP)
    engine.set_auto_stop_enabled(False)
    _silence_run(engine)
    assert engine.auto_stop_s is None
    _stop_at(monkeypatch, engine, 11.0)

    engine.start(run_loop=False)  # the next recording starts fresh
    _silence_run(engine)
    assert engine.auto_stop_s == 5


def test_set_auto_stop_enabled_true_cannot_enable_without_a_window(tmp_path) -> None:
    engine = _engine(tmp_path, auto_stop=AutoStopConfig(silence_seconds=0.0))
    engine.set_auto_stop_enabled(True)
    _silence_run(engine)
    assert engine.auto_stop_s is None


def test_set_auto_stop_enabled_can_switch_it_back_on(tmp_path) -> None:
    engine = _engine(tmp_path, auto_stop=_AUTOSTOP)
    engine.set_auto_stop_enabled(False)
    engine.set_auto_stop_enabled(True)
    _silence_run(engine)
    assert engine.auto_stop_s == 5


# --- the owner file .recording --------------------------------------------------------


def test_start_writes_the_owner_file_and_stop_keeps_it(tmp_path, monkeypatch) -> None:
    engine = _engine(tmp_path)
    directory = engine._recorder.directory
    owner = json.loads((directory / ".recording").read_text(encoding="utf-8"))
    assert owner["pid"] == os.getpid()
    assert owner["started_at"].startswith(directory.name[:4])
    assert not (directory / ".recording.tmp").exists()
    _stop_at(monkeypatch, engine, 0.1)
    assert (directory / ".recording").exists()  # finalize() removes it after the pending marker


def test_owner_file_is_written_through_a_rename(tmp_path, monkeypatch) -> None:
    seen: list[tuple[str, str]] = []
    real_replace = os.replace

    def spy(src, dst):
        seen.append((os.path.basename(src), os.path.basename(dst)))
        real_replace(src, dst)

    monkeypatch.setattr(recorder_engine.os, "replace", spy)
    _engine(tmp_path)
    assert seen == [(".recording.tmp", ".recording")]


def test_a_failed_owner_file_refuses_the_start(tmp_path, monkeypatch) -> None:
    def broken(_src, _dst):
        raise OSError("disk full")

    monkeypatch.setattr(recorder_engine.os, "replace", broken)
    engine = RecorderEngine(out_dir=tmp_path, streams={"self": FakeStream([])})
    with pytest.raises(OSError, match="disk full"):
        engine.start(run_loop=False)
    assert not engine.recording
    assert list(tmp_path.glob("*/.recording")) == []
