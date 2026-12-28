"""The Q5 keep-recording question: server-owned, once per recording, only with Live coach (plan 1.9)."""

from __future__ import annotations

import asyncio
import functools
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from oncue.audio.recorder_engine import EngineSnapshot, StreamSnapshot
from oncue.core.config import AutoStopConfig
from oncue.server import recording
from oncue.server.lifecycle import ServerRuntime
from oncue.server.state import AppState
from tests.test_notetaker_router import _client as _router_client
from tests.test_notetaker_router import _state
from tests.test_recorder_autostop import _engine, _tick
from tests.test_recorder_tap_watchdog import LOUD, ZEROS, PushStream
from tests.test_recorder_tap_watchdog import _engine as _watchdog_engine

ASK, ANSWER = 0.25, 0.6


class SilentEngine:
    markers: list[int] = []

    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self.silent = True
        self.prospect_silent: bool | None = None  # None: follows ``silent``
        self.mic_silent: bool | None = None
        self.prospect_heard = False
        self.tap_state = "ok"
        self.paused = False
        self.stops = 0

    def start(self) -> None:
        return None

    def snapshot(self) -> EngineSnapshot:
        own = {"prospect": self.prospect_silent, "self": self.mic_silent}
        # A track that was never audible keeps a floor peak, like the real level tracker.
        peak = {"prospect": -10.0 if self.prospect_heard else -90.0, "self": -10.0}
        streams = [
            StreamSnapshot(
                label=label, display_db=-90.0, peak_db=peak[label],
                silent=self.silent if own[label] is None else own[label], started=True,
            )
            for label in ("prospect", "self")
        ]
        return EngineSnapshot(
            recording=True,
            elapsed_s=1.0,
            directory=str(self.directory),
            streams=streams,
            paused=self.paused,
            tap_state=self.tap_state,
            speech_seen=True,  # Existing answer/deadline cases model silence after speech.
        )

    def stop(self) -> Path:
        self.stops += 1
        return self.directory


@pytest.fixture(autouse=True)
def _short_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(recording, "SILENCE_ASK_S", ASK)
    monkeypatch.setattr(recording, "SILENCE_ANSWER_S", ANSWER)


def _async(test):
    @functools.wraps(test)
    def wrapper(tmp_path, **fixtures) -> None:
        asyncio.run(test(tmp_path, **fixtures))

    return wrapper


def _runtime(tmp_path: Path) -> ServerRuntime:
    runtime = ServerRuntime(AppState(), tmp_path, "audiotee")
    runtime.transcription.ensure_worker = lambda: None  # type: ignore[method-assign]
    return runtime


def _client(tmp_path: Path, runtime: ServerRuntime) -> tuple[TestClient, ServerRuntime]:
    state = _state(
        tmp_path,
        sessions_dir=lambda: tmp_path,
        state_message=runtime.state_message,
        app_state=runtime.state,
        controller=runtime.controller,
        handle_start=runtime.handle_start,
        handle_consent=runtime.handle_consent,
    )
    return _router_client(state), runtime


async def _start(runtime: ServerRuntime, tmp_path: Path, *, coached: bool = True) -> SilentEngine:
    (tmp_path / "s1").mkdir(exist_ok=True)
    engine = SilentEngine(tmp_path / "s1")
    result = await runtime.controller.start(lambda _source: engine)
    assert result.ok
    runtime.state.recording.coached = coached
    return engine


async def _until(predicate, timeout: float = 3.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while not predicate():
        assert asyncio.get_running_loop().time() < deadline, "condition never became true"
        await asyncio.sleep(0.02)


@pytest.mark.parametrize("track", [None, "prospect", "self"])
def test_coached_silence_clock_waits_for_first_speech(tmp_path, monkeypatch, track) -> None:
    monkeypatch.setattr(recording, "SILENCE_ASK_S", 600.0)
    monkeypatch.setattr(recording, "SILENCE_ANSWER_S", 120.0)
    runtime = _runtime(tmp_path)
    engine = _engine(tmp_path)
    engine.set_auto_stop_enabled(False)  # Live coach owns the silence question and stop.
    runtime.state.recording.engine = engine
    runtime.state.recording.coached = True

    def observe(t, prospect=-90.0, mic=-90.0):
        _tick(engine, t, prospect, mic)
        now = engine._start_monotonic + t
        with monkeypatch.context() as clock:
            clock.setattr(recording.time, "monotonic", lambda: now)
            return runtime.controller._observe_silence(engine.snapshot(now))

    async def run():
        for t in (0.0, 5.0, 600.0, 1200.0, 1800.0):
            assert not observe(t)
            assert runtime.controller.silence_prompt() is None
            assert runtime.state.recording.silent_since is None
            assert engine.recording and engine.auto_stop_s is None
        if track is None:
            return
        assert not observe(1801.0, -10.0 if track == "prospect" else -90.0, -10.0 if track == "self" else -90.0)
        assert not observe(1806.0)  # The existing level tracker now reports both tracks silent.
        assert not observe(2405.0)
        assert observe(2406.0)  # Exactly ten minutes after the first silent snapshot following speech.
        prompt = runtime.controller.silence_prompt()
        assert prompt["state"] == "pending" and prompt["silence_s"] == 600
        assert prompt["deadline"] - prompt["asked_at"] == 120
        assert engine.recording and engine.auto_stop_s is None

    try:
        asyncio.run(run())
    finally:
        engine.stop()


@_async
async def test_keep_resolves_once_and_the_question_never_comes_back(tmp_path) -> None:
    runtime = _runtime(tmp_path)
    engine = await _start(runtime, tmp_path)
    controller = runtime.controller
    await _until(lambda: controller.silence_prompt() is not None)
    asked = controller.silence_prompt()
    assert asked["state"] == "pending" and asked["deadline"] > asked["asked_at"]
    assert (await controller.answer_silence("keep")).ok
    assert controller.silence_prompt()["state"] == "resolved"
    await asyncio.sleep(ASK + ANSWER + 0.3)  # past both windows: no repeat, no deadline stop
    assert controller.silence_prompt() == {**asked, "state": "resolved"}
    assert engine.stops == 0 and runtime.state.recording.engine is engine
    again = await controller.answer_silence("keep")
    assert (again.ok, again.reason) == (False, "not_pending")
    await controller.stop()


@_async
async def test_no_answer_stops_through_finalize_and_the_audio_is_queued(tmp_path) -> None:
    runtime = _runtime(tmp_path)
    engine = await _start(runtime, tmp_path)
    await _until(lambda: engine.stops == 1 and runtime.transcription.pending == 1)
    assert runtime.state.recording.engine is None
    # kept and transcribed as after any stop
    assert runtime.controller.silence_prompt() is None
    assert runtime.state_message()["silence_prompt"] is None


@_async
async def test_stop_answer_finalises_and_a_late_answer_is_refused(tmp_path) -> None:
    runtime = _runtime(tmp_path)
    engine = await _start(runtime, tmp_path)
    await _until(lambda: runtime.controller.silence_prompt() is not None)
    assert (await runtime.controller.answer_silence("stop")).ok
    assert engine.stops == 1 and runtime.transcription.pending == 1
    for answer in ("keep", "stop"):
        late = await runtime.controller.answer_silence(answer)
        assert (late.ok, late.reason) == (False, "not_recording")
    assert engine.stops == 1


@_async
async def test_the_pending_state_is_the_same_for_a_late_or_reconnected_view(tmp_path) -> None:
    runtime = _runtime(tmp_path)
    await _start(runtime, tmp_path)
    await _until(lambda: runtime.controller.silence_prompt() is not None)
    first, second = runtime.state_message()["silence_prompt"], runtime.state_message()["silence_prompt"]
    assert first == second and first["state"] == "pending"  # not a fresh timer per connection
    await runtime.controller.answer_silence("keep")
    assert runtime.state_message()["silence_prompt"]["state"] == "resolved"
    await runtime.controller.stop()


@_async
async def test_without_live_coach_there_is_no_question(tmp_path) -> None:
    runtime = _runtime(tmp_path)
    engine = await _start(runtime, tmp_path, coached=False)
    await asyncio.sleep(ASK + ANSWER + 0.3)
    assert runtime.controller.silence_prompt() is None
    assert engine.stops == 0  # the engine's own 120 s auto-stop is the only stop here
    await runtime.controller.stop()


@_async
async def test_sound_or_a_pause_restarts_the_silence_clock(tmp_path) -> None:
    runtime = _runtime(tmp_path)
    engine = await _start(runtime, tmp_path)
    for _ in range(4):
        engine.silent = True
        await asyncio.sleep(ASK * 0.6)
        engine.silent = False  # a word resets the stretch
        await asyncio.sleep(0.15)
    assert runtime.controller.silence_prompt() is None
    engine.silent, engine.paused = True, True
    await asyncio.sleep(ASK + 0.3)
    assert runtime.controller.silence_prompt() is None  # a pause is not silence
    await runtime.controller.stop()


def test_the_route_refuses_a_bad_answer_and_an_answer_with_no_recording(tmp_path) -> None:
    runtime = _runtime(tmp_path)
    client = _client(tmp_path, runtime)[0]
    assert client.post("/api/recording/silence-answer", json={"answer": "maybe"}).status_code == 400
    assert client.post("/api/recording/silence-answer", json={}).status_code == 400
    late = client.post("/api/recording/silence-answer", json={"answer": "keep"})
    assert late.status_code == 409 and late.json()["detail"] == "not_recording"
    status = client.get("/status").json()
    assert status["silence_prompt"] is None


@pytest.mark.parametrize(
    "host,origin", [("203.0.113.9", "http://127.0.0.1:8780"), ("127.0.0.1", "https://foreign.example")]
)
def test_silence_answer_refuses_non_local_requests(tmp_path, host, origin) -> None:
    client = _router_client(_state(tmp_path), host=host)
    response = client.post("/api/recording/silence-answer", json={"answer": "keep"}, headers={"origin": origin})
    assert response.status_code == 403


# --- prospect-quiet trigger: the other side is quiet while the microphone keeps speaking ---


@pytest.fixture
def quiet_window(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RECORDER_PROSPECT_QUIET_ASK_SECONDS", str(ASK))
    monkeypatch.setattr(recording, "SILENCE_ASK_S", 600.0)  # the both-silent question stays out of the way


async def _heard_then_quiet(runtime, tmp_path, *, coached=False) -> SilentEngine:
    """Prospect audible once, then quiet while the microphone speaks."""
    engine = await _start(runtime, tmp_path, coached=coached)
    engine.prospect_silent, engine.mic_silent, engine.prospect_heard = False, False, True
    await asyncio.sleep(0.2)
    engine.prospect_silent = True
    return engine


@pytest.mark.parametrize("coached", [False, True])
@_async
async def test_prospect_quiet_asks_with_or_without_live_coach(tmp_path, quiet_window, coached) -> None:
    runtime = _runtime(tmp_path)
    await _heard_then_quiet(runtime, tmp_path, coached=coached)
    await _until(lambda: runtime.controller.silence_prompt() is not None)
    prompt = runtime.controller.silence_prompt()
    assert (prompt["reason"], prompt["state"]) == ("prospect_quiet", "pending")
    assert prompt["minutes"] >= 1 and prompt["deadline"] > prompt["asked_at"]
    await runtime.controller.stop()


@_async
async def test_the_both_silent_question_carries_reason_silence(tmp_path) -> None:
    runtime = _runtime(tmp_path)
    await _start(runtime, tmp_path)
    await _until(lambda: runtime.controller.silence_prompt() is not None)
    assert runtime.controller.silence_prompt()["reason"] == "silence"
    await runtime.controller.stop()


@_async
async def test_no_question_when_the_prospect_was_never_heard(tmp_path, quiet_window) -> None:
    runtime = _runtime(tmp_path)
    engine = await _start(runtime, tmp_path, coached=False)
    engine.prospect_silent, engine.mic_silent = True, False
    await asyncio.sleep(ASK + 0.4)
    assert runtime.controller.silence_prompt() is None
    await runtime.controller.stop()


@pytest.mark.parametrize("tap_state", ["lost", "gave_up", "no_system_audio"])
@_async
async def test_question_is_asked_whatever_the_tap_state(tmp_path, quiet_window, tap_state) -> None:
    runtime = _runtime(tmp_path)
    engine = await _heard_then_quiet(runtime, tmp_path)
    engine.tap_state = tap_state
    await _until(lambda: runtime.controller.silence_prompt() is not None)
    assert runtime.controller.silence_prompt()["reason"] == "prospect_quiet"
    await runtime.controller.stop()


@_async
async def test_a_finished_call_with_a_lost_tap_asks_with_the_real_engine(tmp_path, monkeypatch) -> None:
    """Codex repro: the tap delivers exact zeros while the mic keeps the room; tap_state turns "lost"."""
    # Longer than the 30 s the tap needs to read as lost.
    monkeypatch.setenv("RECORDER_PROSPECT_QUIET_ASK_SECONDS", "40")
    monkeypatch.setattr(recording, "SILENCE_ASK_S", 600.0)
    runtime = _runtime(tmp_path)
    controller, rec = runtime.controller, runtime.state.recording
    threshold, window = AutoStopConfig.from_env().threshold_db("prospect"), controller._prospect_quiet_window()
    rec.prospect_threshold_db, rec.prospect_quiet_window_s = threshold, window
    clock = [1000.0]
    monkeypatch.setattr(recording.time, "monotonic", lambda: clock[0])
    prospect, mic = PushStream(), PushStream()
    engine = _watchdog_engine(tmp_path, prospect, mic)
    engine.start(run_loop=False)
    rec.engine = engine
    t0 = engine._start_monotonic
    # Level snapshots the way the controller loop takes them, on a shared virtual clock.
    for t in range(1, 100):
        prospect.frame = LOUD if t <= 3 else ZEROS  # a live call, then exact zeros from the tap
        mic.frame = LOUD  # the room keeps talking
        engine.pump(t0 + t)
        clock[0] = 1000.0 + t
        controller._observe_silence(engine.snapshot(t0 + t))
        if t == 3:
            assert rec.prospect_heard
    assert engine.snapshot(t0 + 99).tap_state == "lost"
    prompt = controller.silence_prompt()
    assert prompt is not None and (prompt["reason"], prompt["state"]) == ("prospect_quiet", "pending")


@_async
async def test_no_question_while_paused_or_when_the_mic_is_quiet_too(tmp_path, quiet_window) -> None:
    runtime = _runtime(tmp_path)
    engine = await _heard_then_quiet(runtime, tmp_path)
    engine.paused = True
    await asyncio.sleep(ASK + 0.4)
    assert runtime.controller.silence_prompt() is None
    engine.paused, engine.mic_silent = False, True  # both quiet: the other paths own it
    await asyncio.sleep(ASK + 0.4)
    assert runtime.controller.silence_prompt() is None
    await runtime.controller.stop()


@_async
async def test_prospect_sound_resolves_the_pending_question(tmp_path, quiet_window) -> None:
    runtime = _runtime(tmp_path)
    engine = await _heard_then_quiet(runtime, tmp_path)
    await _until(lambda: runtime.controller.silence_prompt() is not None)
    task = runtime.state.recording.silence_task
    engine.prospect_silent = False
    await _until(lambda: runtime.controller.silence_prompt()["state"] == "resolved")
    await asyncio.sleep(0)
    assert task.cancelled() or task.done()
    assert runtime.state.recording.silence_task is None
    await asyncio.sleep(ANSWER + 0.2)
    assert engine.stops == 0 and runtime.state.recording.engine is engine
    await runtime.controller.stop()


@_async
async def test_no_answer_to_the_prospect_quiet_question_stops_the_recording(tmp_path, quiet_window) -> None:
    runtime = _runtime(tmp_path)
    engine = await _heard_then_quiet(runtime, tmp_path)
    await _until(lambda: engine.stops == 1 and runtime.transcription.pending == 1)
    assert runtime.state.recording.engine is None


@_async
async def test_keep_asks_again_only_after_another_full_window(tmp_path, quiet_window) -> None:
    runtime = _runtime(tmp_path)
    await _heard_then_quiet(runtime, tmp_path)
    await _until(lambda: runtime.controller.silence_prompt() is not None)
    first = runtime.controller.silence_prompt()
    assert (await runtime.controller.answer_silence("keep")).ok
    await asyncio.sleep(ASK * 0.5)
    assert runtime.controller.silence_prompt()["state"] == "resolved"  # less than a full window
    await _until(lambda: runtime.controller.silence_prompt()["state"] == "pending")
    assert runtime.controller.silence_prompt()["asked_at"] >= first["asked_at"] + ASK
    await runtime.controller.stop()


@pytest.mark.parametrize("value", ["0", "-5"])
@_async
async def test_a_window_of_zero_or_less_switches_it_off(tmp_path, quiet_window, monkeypatch, value) -> None:
    monkeypatch.setenv("RECORDER_PROSPECT_QUIET_ASK_SECONDS", value)
    runtime = _runtime(tmp_path)
    await _heard_then_quiet(runtime, tmp_path)
    await asyncio.sleep(ASK + 0.4)
    assert runtime.controller.silence_prompt() is None
    await runtime.controller.stop()


@_async
async def test_the_two_triggers_do_not_block_each_other(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("RECORDER_PROSPECT_QUIET_ASK_SECONDS", str(ASK))
    runtime = _runtime(tmp_path)
    engine = await _heard_then_quiet(runtime, tmp_path, coached=True)
    await _until(lambda: runtime.controller.silence_prompt() is not None)
    assert runtime.controller.silence_prompt()["reason"] == "prospect_quiet"
    await runtime.controller.answer_silence("keep")
    engine.silent, engine.prospect_silent, engine.mic_silent = True, None, None  # now both quiet
    await _until(lambda: runtime.controller.silence_prompt()["reason"] == "silence")
    assert runtime.controller.silence_prompt()["state"] == "pending"
    await runtime.controller.stop()


def test_silence_is_not_asked_again_after_a_later_prospect_quiet_question(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("RECORDER_PROSPECT_QUIET_ASK_SECONDS", str(ASK))

    async def run():
        runtime = _runtime(tmp_path)
        engine = await _start(runtime, tmp_path)
        controller = runtime.controller
        engine.prospect_heard = True
        await _until(lambda: controller.silence_prompt() is not None)
        assert controller.silence_prompt()["reason"] == "silence"
        assert (await controller.answer_silence("keep")).ok
        engine.silent, engine.prospect_silent, engine.mic_silent = False, True, False
        await _until(lambda: controller.silence_prompt()["reason"] == "prospect_quiet")
        assert (await controller.answer_silence("keep")).ok
        engine.silent, engine.prospect_silent, engine.mic_silent = True, None, None
        await asyncio.sleep(ASK + 0.5)
        prompt = controller.silence_prompt()
        assert (prompt["reason"], prompt["state"]) == ("prospect_quiet", "resolved")
        await controller.stop()

    asyncio.run(run())


def test_the_default_window_is_three_minutes_and_a_blank_value_uses_it(monkeypatch) -> None:
    monkeypatch.setenv("RECORDER_PROSPECT_QUIET_ASK_SECONDS", " ")
    assert recording.RecordingController._prospect_quiet_window() == 180.0
    monkeypatch.setenv("RECORDER_PROSPECT_QUIET_ASK_SECONDS", "abc")
    with pytest.raises(ValueError):
        recording.RecordingController._prospect_quiet_window()


@pytest.mark.parametrize("name", ["RECORDER_PROSPECT_QUIET_ASK_SECONDS", "RECORDER_AUTOSTOP_SILENCE_SECONDS"])
@_async
async def test_an_invalid_setting_fails_the_start_gracefully(tmp_path, monkeypatch, name) -> None:
    monkeypatch.setenv(name, "abc")
    runtime = _runtime(tmp_path)
    built: list[str] = []
    result = await runtime.controller.start(lambda source: built.append(source))
    assert not result.ok
    assert result.status == "failed"
    assert name in (result.reason or "")
    assert not built
    rec = runtime.state.recording
    assert rec.engine is None and not rec.starting
