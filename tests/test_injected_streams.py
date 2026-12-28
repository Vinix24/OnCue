"""Live coach modules on an injected recording stream (plan een-server 1.4, deliverable P5).

The transcriber, talk-time and reports run on someone else's recording: the subscriptions
come from a ``RecordingBus``, no capture of their own is opened, nothing writes a WAV of its
own, and the transcriber's segments carry the recording's offsets.
"""

from __future__ import annotations

import asyncio
import json
import socket
import wave
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from oncue.audio import recorder as recorder_mod
from oncue.audio.recording_bus import RecordingBus, TimedFrame, injected_speakers
from oncue.core.config import TalkTimeConfig, TranscriberConfig
from oncue.modules.reports import __main__ as reports_main
from oncue.modules.reports import generator
from oncue.modules.reports.enrichment import ReportEnrichment, wait_for_pending_reports
from oncue.modules.reports.session import SessionData as TrackerSessionData
from oncue.modules.talk_time import __main__ as talk_time_main
from oncue.modules.talk_time.tracker import TalkTimeTracker
from oncue.modules.talk_time.vad import VADProcessor
from oncue.modules.transcriber import __main__ as transcriber_main
from oncue.modules.transcriber import audio_bufferer as bufferer_mod
from oncue.modules.transcriber import inference_worker as worker_mod
from oncue.modules.transcriber.audio_bufferer import AudioBufferer
from oncue.modules.transcriber.inference_queue import SharedInferenceQueue

FRAME = 1024  # samples, 64 ms at 16 kHz
FRAME_MS = 64
LOUD = (0.3 * np.sin(np.linspace(0, 200 * np.pi, FRAME))).astype(np.float32)
QUIET = np.zeros(FRAME, dtype=np.float32)


def _forbidden(name: str):
    def _raise(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError(f"{name} must not run in injected mode")

    return _raise


def _no_rms_vad(monkeypatch: pytest.MonkeyPatch) -> None:
    """RMS gating in the bufferer: deterministic, no model."""
    monkeypatch.setattr(bufferer_mod, "load_silero_model", _forbidden("silero"))


async def _wait_for(predicate, timeout: float = 10.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while not predicate():
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError("condition not reached in time")
        await asyncio.sleep(0.02)


# ------------------------------------------------------------------ injected_speakers


def test_injected_speakers_are_the_subscription_labels_in_order() -> None:
    bus = RecordingBus()
    streams = [bus.subscribe("prospect", consumer="t"), bus.subscribe("self", consumer="t")]
    assert injected_speakers(streams) == ("prospect", "self")


@pytest.mark.parametrize("case", ["empty", "foreign", "unknown_label", "twice"])
def test_injected_speakers_refuse_a_wrong_injection(case: str) -> None:
    bus = RecordingBus()
    streams: list[Any] = {
        "empty": [],
        "foreign": [object()],
        "unknown_label": [bus.subscribe("room", consumer="t")],
        "twice": [bus.subscribe("self", consumer="t"), bus.subscribe("self", consumer="t")],
    }[case]
    with pytest.raises(ValueError):
        injected_speakers(streams)


# ------------------------------------------------------------------ transcriber


def test_transcriber_never_builds_its_own_capture_when_streams_are_injected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(transcriber_main, "DualAudioCapture", _forbidden("DualAudioCapture"))
    bus = RecordingBus()
    injected = [bus.subscribe("self", consumer="transcriber"), bus.subscribe("prospect", consumer="transcriber")]

    streams, speakers = transcriber_main._build_audio_streams(
        transcriber_main._load_audio_config(), "prospect", injected=injected
    )

    assert streams == injected
    assert speakers == ("self", "prospect")


class _FakeBackend:
    def __init__(self) -> None:
        self.heard: list[int] = []

    async def start(self, _stop: asyncio.Event) -> None:
        return None

    async def warmup(self) -> None:
        return None

    async def transcribe(self, audio: np.ndarray) -> str:
        self.heard.append(len(audio))
        return "het budget is rond"

    async def stop(self) -> None:
        return None


class _FakeWs:
    closed = False

    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []

    async def send(self, raw: str) -> None:
        self.sent.append(json.loads(raw))

    async def close(self) -> None:
        return None


async def test_a_bus_subscription_transcribes_a_segment_on_recording_time(monkeypatch: pytest.MonkeyPatch) -> None:
    """The real transcriber main on injected subscriptions, with a fake backend only."""
    backend = _FakeBackend()
    ws = _FakeWs()

    async def _connect(*_args: Any, **_kwargs: Any) -> _FakeWs:
        return ws

    async def _no_broadcast(*_args: Any) -> None:
        return None

    async def _no_config_events(*_args: Any, **_kwargs: Any) -> None:
        await asyncio.Event().wait()

    monkeypatch.setattr(transcriber_main, "load_env", lambda: None)
    monkeypatch.setattr(transcriber_main, "configure_logging", lambda: None)
    monkeypatch.setattr(transcriber_main, "_hub_available", lambda *_a, **_k: True)
    monkeypatch.setattr(transcriber_main, "_load_transcription_engine", lambda: "direct")
    monkeypatch.setattr(transcriber_main, "_backend_config", lambda *_a: {})
    monkeypatch.setattr(transcriber_main, "create_backend", lambda _config: backend)
    monkeypatch.setattr(transcriber_main, "broadcast", _no_broadcast)
    monkeypatch.setattr(transcriber_main, "_listen_config_events", _no_config_events)
    monkeypatch.setattr(transcriber_main, "DualAudioCapture", _forbidden("DualAudioCapture"))
    monkeypatch.setattr(recorder_mod, "start_session_recording", _forbidden("start_session_recording"))
    monkeypatch.setattr(worker_mod.websockets, "connect", _connect)
    _no_rms_vad(monkeypatch)

    bus = RecordingBus()
    self_sub = bus.subscribe("self", consumer="transcriber")
    prospect_sub = bus.subscribe("prospect", consumer="transcriber")
    # Late attach: the recording is already a minute in, 25 voiced frames from 60 000 ms.
    for i in range(25):
        bus.publish("prospect", LOUD, 60_000 + i * FRAME_MS)

    stop_event = asyncio.Event()
    task = asyncio.create_task(
        transcriber_main.main(
            transcriber_config=TranscriberConfig(eager_warmup=True),
            stop_event=stop_event,
            register_signals=False,
            audio_streams=[self_sub, prospect_sub],
        )
    )
    try:
        await _wait_for(lambda: any(m.get("type") == "transcript" for m in ws.sent))
    finally:
        stop_event.set()
        await asyncio.wait_for(task, timeout=10)

    [final] = [m for m in ws.sent if m.get("type") == "transcript"]
    assert final["speaker"] == "prospect"
    assert final["text"] == "het budget is rond"
    assert (final["start_ms"], final["end_ms"]) == (60_000, 60_000 + 25 * FRAME_MS)
    assert backend.heard == [25 * FRAME]
    assert recorder_mod.get_active_recorder() is None
    # The bufferers closed their own subscriptions on the way out.
    assert bus._subscribers == []


class _SpyRecorder:
    def __init__(self) -> None:
        self.chunks = 0

    def write_chunk(self, *_args: Any) -> None:
        self.chunks += 1


async def test_bufferer_flushes_at_a_recording_gap_and_writes_no_wav(monkeypatch: pytest.MonkeyPatch) -> None:
    _no_rms_vad(monkeypatch)
    spy = _SpyRecorder()
    monkeypatch.setattr(bufferer_mod, "get_active_recorder", lambda: spy)
    bus = RecordingBus()
    sub = bus.subscribe("self", consumer="transcriber")
    for i in range(5):
        bus.publish("self", LOUD, i * FRAME_MS)
    # Dropped frames: the next frame arrives five seconds later; the gap stays a gap.
    bus.publish("self", LOUD, 5_000)
    queue = SharedInferenceQueue()
    bufferer = AudioBufferer(sub, queue, priority=0, speaker="self", min_segment_seconds=0.0, pre_roll_ms=0)

    stop_event = asyncio.Event()
    task = asyncio.create_task(bufferer.run(stop_event))
    try:
        await _wait_for(lambda: queue.qsize() >= 1)
    finally:
        stop_event.set()
        await task

    item = await queue.get()
    assert (item.start_ms, item.end_ms) == (0, 5 * FRAME_MS)
    assert len(item.audio) == 5 * FRAME
    assert bufferer._cursor_ms == 5_000 + FRAME_MS
    assert spy.chunks == 0


async def test_bufferer_flushes_at_a_single_dropped_frame(monkeypatch: pytest.MonkeyPatch) -> None:
    _no_rms_vad(monkeypatch)
    bus = RecordingBus()
    sub = bus.subscribe("self", consumer="transcriber")
    for i in range(5):
        bus.publish("self", LOUD, i * FRAME_MS)
    # Frame 5 was dropped: the next offset jumps exactly one chunk; that is still a gap.
    bus.publish("self", LOUD, 6 * FRAME_MS)
    queue = SharedInferenceQueue()
    bufferer = AudioBufferer(sub, queue, priority=0, speaker="self", min_segment_seconds=0.0, pre_roll_ms=0)

    stop_event = asyncio.Event()
    task = asyncio.create_task(bufferer.run(stop_event))
    try:
        await _wait_for(lambda: queue.qsize() >= 1)
    finally:
        stop_event.set()
        await task

    item = await queue.get()
    assert (item.start_ms, item.end_ms) == (0, 5 * FRAME_MS)
    assert len(item.audio) == 5 * FRAME


async def test_bufferer_refuses_an_injected_frame_without_an_integer_offset(monkeypatch: pytest.MonkeyPatch) -> None:
    _no_rms_vad(monkeypatch)
    bus = RecordingBus()
    sub = bus.subscribe("self", consumer="transcriber")
    sub._offer(TimedFrame(data=LOUD, offset_ms=None))  # type: ignore[arg-type]
    bufferer = AudioBufferer(sub, SharedInferenceQueue(), priority=0, speaker="self")

    with pytest.raises(TypeError, match="recording offset"):
        await asyncio.wait_for(bufferer.run(asyncio.Event()), timeout=5)


# ------------------------------------------------------------------ talk-time


def _fake_vad_model(audio: Any, _sample_rate: int | None = None) -> float:
    return 1.0 if float(np.abs(np.asarray(audio)).mean()) > 0.1 else 0.0


@pytest.mark.parametrize("label", ["self", "prospect"])
async def test_talk_time_counts_a_single_injected_side(label: str) -> None:
    bus = RecordingBus()
    sub = bus.subscribe(label, consumer="talk_time")
    for i in range(10):
        bus.publish(label, LOUD, i * FRAME_MS)
    for i in range(10, 20):
        bus.publish(label, QUIET, i * FRAME_MS)

    primary, system, speaker = talk_time_main._injected_streams([sub])
    assert (primary, system, speaker) == (sub, None, label)
    tracker = TalkTimeTracker(TalkTimeConfig())
    vad = VADProcessor(_fake_vad_model, speaker, sample_rate=16000)

    async def _no_event() -> None:
        return None

    stop_event = asyncio.Event()
    task = asyncio.create_task(
        talk_time_main._run_audio_loop(
            tracker,
            stop_event,
            primary_stream=primary,
            system_stream=system,
            primary_vad=vad,
            vad_prospect=None,
            on_speech_event=_no_event,
            should_publish=lambda: False,
        )
    )
    try:
        await _wait_for(lambda: sub._queue.empty())
        await asyncio.sleep(0.05)
    finally:
        stop_event.set()
        await task

    spoken = {"self": tracker._cumulative_self_ms, "prospect": tracker._cumulative_prospect_ms}
    assert spoken[label] == 10 * FRAME_MS
    assert spoken["prospect" if label == "self" else "self"] == 0


def test_talk_time_takes_self_as_primary_when_both_sides_are_injected() -> None:
    bus = RecordingBus()
    prospect = bus.subscribe("prospect", consumer="talk_time")
    me = bus.subscribe("self", consumer="talk_time")
    assert talk_time_main._injected_streams([prospect, me]) == (me, prospect, "self")


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


class _FakePublisher:
    def __init__(self, *_args: Any, **_kwargs: Any) -> None:
        return None

    async def __aenter__(self) -> _FakePublisher:
        return self

    async def __aexit__(self, *_exc: object) -> bool:
        return False


async def test_talk_time_main_runs_on_injected_streams_without_its_own_capture(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _no_config_events(*_args: Any, **_kwargs: Any) -> None:
        await asyncio.Event().wait()

    monkeypatch.setenv("WS_HUB_PORT", str(_free_port()))
    monkeypatch.setattr(talk_time_main, "load_env", lambda: None)
    monkeypatch.setattr(talk_time_main, "configure_logging", lambda: None)
    monkeypatch.setattr(talk_time_main, "run_hub", lambda *_a: None)
    monkeypatch.setattr(talk_time_main, "load_silero_model", lambda: _fake_vad_model)
    monkeypatch.setattr(talk_time_main, "TalkTimePublisher", _FakePublisher)
    monkeypatch.setattr(talk_time_main, "_listen_config_events", _no_config_events)
    monkeypatch.setattr(talk_time_main, "DualAudioCapture", _forbidden("DualAudioCapture"))
    monkeypatch.setattr(recorder_mod, "start_session_recording", _forbidden("start_session_recording"))
    bus = RecordingBus()
    streams = [bus.subscribe("self", consumer="talk_time"), bus.subscribe("prospect", consumer="talk_time")]
    other = bus.subscribe("self", consumer="transcriber")
    stop_event = asyncio.Event()
    stop_event.set()

    await talk_time_main.main(stop_event=stop_event, register_signals=False, audio_streams=streams)

    # Only talk-time's own subscriptions are closed; another consumer keeps listening.
    assert bus._subscribers == [other]


@pytest.mark.parametrize(("self_s", "prospect_s", "expected"), [(14, 7, 0.67), (7, 14, 0.33), (0, 0, None)])
async def test_talk_time_shares_match_real_speech_in_recorder_frames(
    monkeypatch: pytest.MonkeyPatch, self_s: int, prospect_s: int, expected: float | None
) -> None:
    """The real Silero model on the recorder's 1024-sample frames, as in the Mac app: a frame of that size
    stopped the module, and one model shared by two speakers counted 7 s of speech as 2 s."""
    trackers: list[TalkTimeTracker] = []

    class _Publisher(_FakePublisher):
        def __init__(self, tracker: TalkTimeTracker, **_kwargs: Any) -> None:
            trackers.append(tracker)

    async def _no_config_events(*_args: Any, **_kwargs: Any) -> None:
        await asyncio.Event().wait()

    monkeypatch.setenv("WS_HUB_PORT", str(_free_port()))
    monkeypatch.setattr(talk_time_main, "load_env", lambda: None)
    monkeypatch.setattr(talk_time_main, "configure_logging", lambda: None)
    monkeypatch.setattr(talk_time_main, "run_hub", lambda *_a: None)
    monkeypatch.setattr(talk_time_main, "TalkTimePublisher", _Publisher)
    monkeypatch.setattr(talk_time_main, "_listen_config_events", _no_config_events)
    with wave.open(str(Path(__file__).parent / "fixtures/entity_recall_demo/sample.wav")) as source:
        speech = np.frombuffer(source.readframes(16000 * 14), dtype=np.int16).astype(np.float32) / 32768
    silence = np.zeros(16000, dtype=np.float32)
    tracks = {
        "self": np.concatenate([speech[: self_s * 16000], np.tile(silence, 24 - self_s)]),
        "prospect": np.concatenate(
            [np.tile(silence, self_s + 1), speech[: prospect_s * 16000], np.tile(silence, 23 - self_s - prospect_s)]
        ),
    }
    bus = RecordingBus(queue_frames=1000)
    streams = [bus.subscribe(label, consumer="talk_time") for label in tracks]
    for start in range(0, 24 * 16000 - FRAME + 1, FRAME):
        for label, track in tracks.items():
            bus.publish(label, track[start : start + FRAME], start // 16)
    stop_event = asyncio.Event()
    module = asyncio.create_task(
        talk_time_main.main(stop_event=stop_event, register_signals=False, audio_streams=streams)
    )
    while not module.done() and not all(stream._queue.empty() for stream in streams):
        await asyncio.sleep(0.02)
    stop_event.set()
    await asyncio.wait_for(module, timeout=10)

    state = trackers[0].get_state(24000)
    if expected is None:
        assert state.cumulative_self_pct == state.cumulative_prospect_pct == 0.0
    else:
        assert state.cumulative_self_pct == pytest.approx(expected, abs=0.03)


# ------------------------------------------------------------------ reports


class _NoSelfLinesTracker:
    def __init__(self, **_kwargs: Any) -> None:
        return None

    async def start_session(self) -> None:
        return None

    async def end_session(self) -> TrackerSessionData:
        return TrackerSessionData(
            session_id="session-injected",
            started_at="2026-11-24T10:00:00+00:00",
            ended_at="2026-11-24T10:01:00+00:00",
            prospect_name=None,
            prospect_company=None,
            context_docs=[],
            transcript=[{"speaker": "prospect", "text": "Wat kost het?", "start_ms": 0, "end_ms": 2000}],
            pain_points=[],
            talk_time_snapshots=[],
            phase_transitions=[],
            coaching_alerts=[],
            summaries=[],
        )


class _NoConversionStore:
    def note_tier(self, _tier: str) -> None:
        return None

    def record_gap_shown(self, _session_id: str) -> None:
        return None


class _SilentWs:
    async def __aenter__(self) -> _SilentWs:
        return self

    async def __aexit__(self, *_exc: object) -> bool:
        return False

    async def send(self, _raw: str) -> None:
        return None


async def test_reports_batch_the_injected_recordings_self_wav(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    audio_dir = tmp_path / "recording"
    audio_dir.mkdir()
    (audio_dir / "self.wav").write_bytes(b"")
    batched: list[Path] = []

    async def _batch(path: Path) -> list[dict[str, object]]:
        batched.append(path)
        return [{"speaker": "self", "text": "Dat hangt ervan af.", "start_ms": 2000, "end_ms": 3000}]

    async def _enrich(*_args: Any, **_kwargs: Any) -> ReportEnrichment:
        return ReportEnrichment(gesprek_gevoerd=True, short_summary="", overview="", keywords=[], action_items=[])

    monkeypatch.setenv("SHUTDOWN_TOKEN", "test-token")
    monkeypatch.setattr(generator, "REPORTS_DIR", tmp_path / "reports")
    monkeypatch.setattr(reports_main, "load_env", lambda: None)
    monkeypatch.setattr(reports_main, "configure_logging", lambda: None)
    monkeypatch.setattr(reports_main, "SessionTracker", _NoSelfLinesTracker)
    monkeypatch.setattr(reports_main, "SessionStore", lambda: None)
    monkeypatch.setattr(reports_main, "ConversionCounterStore", _NoConversionStore)
    monkeypatch.setattr(reports_main, "get_active_recorder", _forbidden("get_active_recorder"))
    monkeypatch.setattr(reports_main, "_batch_transcribe_self_wav", _batch)
    monkeypatch.setattr(reports_main, "enrich_report", _enrich)
    monkeypatch.setattr(reports_main.websockets, "connect", lambda _url: _SilentWs())
    monkeypatch.setattr(recorder_mod, "start_session_recording", _forbidden("start_session_recording"))
    stop_event = asyncio.Event()
    stop_event.set()

    await reports_main.main(stop_event=stop_event, register_signals=False, audio_dir=audio_dir)
    await wait_for_pending_reports()

    assert batched == [audio_dir / "self.wav"]
    [report_path] = (tmp_path / "reports").glob("*_report.json")
    assert "Dat hangt ervan af." in report_path.read_text(encoding="utf-8")
