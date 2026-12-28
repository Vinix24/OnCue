"""Microphone release finishes only the accepted prompt's recording."""

import asyncio
import time
from functools import partial

import numpy as np
import pytest

from oncue.audio import mic_trigger, mic_usage
from oncue.audio.mic_usage import MicUsageOk, MicUsageReadError, MicUsageUnavailable, MicUser
from oncue.audio.recorder_engine import RecorderEngine
from oncue.audio.recording_bus import RecordingBus
from oncue.core.autostart_monitor import AutostartMonitorConfig, RuntimeAutostartMonitor, set_active_monitor
from oncue.server import lifecycle
from oncue.server.state import AppState
from oncue.websocket import hub
from oncue.wizard.steps import StepResult

TEAMS = MicUsageOk((MicUser(100, "com.microsoft.teams2"),))
EMPTY = MicUsageOk(())


@pytest.mark.parametrize("bad", [MicUsageReadError("failed"), MicUsageUnavailable("unknown"), None, {}, "unknown"])
def test_armed_absence_streak_pauses_on_bad_reads_and_callback_fires_once(bad):
    observation, ended = [TEAMS], []
    trigger = mic_trigger.MicTrigger(start_debounce_s=0, release_debounce_s=0, reader=lambda: observation[0])
    now = [0.0]
    monitor = RuntimeAutostartMonitor(
        config=AutostartMonitorConfig(debounce_arm_polls=1, debounce_disarm_polls=2),
        detect_fn=trigger.detect_video, telephony_detect_fn=trigger.detect_telephony,
        consent_arm_check=lambda: StepResult(ok=True, message="enabled"), clock=lambda: now[0],
    )
    monitor.on_call_ended = lambda prompt_id, source: ended.append((prompt_id, source))
    trigger.poll()
    monitor.tick()
    prompt_id = monitor.pending_prompt()["prompt_id"]
    assert monitor.confirm_consent(prompt_id)
    for result, timestamp in [(EMPTY, 1), (bad, 2), (bad, 40)]:
        observation[0], now[0] = result, timestamp
        trigger.poll()
        assert monitor.tick() == "armed"
        assert ended == []
    observation[0] = EMPTY
    for _ in range(3):
        trigger.poll()
        assert monitor.tick() == "idle"
    assert ended == [(prompt_id, "video")]


@pytest.fixture
async def call(tmp_path, monkeypatch):
    runtime = lifecycle.ServerRuntime(AppState(), tmp_path, "unused")
    bus = RecordingBus()
    streams = {label: bus.subscribe(label, consumer="recorder") for label in ("self", "prospect")}
    monkeypatch.setattr(lifecycle, "RecorderEngine", partial(RecorderEngine, streams=streams))
    monkeypatch.setenv("CONSENT_TRACKING_ENABLED", "false")
    monkeypatch.setattr(hub.hub_core, "get_state", lambda: runtime.state)
    observation = {"result": TEAMS, "now": 0.0}
    monkeypatch.setattr(mic_trigger, "MicTrigger", partial(
        mic_trigger.MicTrigger, reader=lambda: observation["result"], clock=lambda: observation["now"]))
    monkeypatch.setattr(mic_usage, "mic_usage_available", lambda: True)
    monkeypatch.setattr("sys.platform", "darwin")
    monkeypatch.setenv("AUTOSTART_POLL_INTERVAL_S", "1")
    monkeypatch.setenv("AUTOSTART_DEBOUNCE_ARM_POLLS", "1")
    monkeypatch.setenv("AUTOSTART_DEBOUNCE_DISARM_POLLS", "2")
    monitor = hub._make_autostart_monitor(one_server=True, on_call_ended=runtime.stop_for_prompt)
    monitor.consent_arm_check = lambda: StepResult(ok=True, message="enabled")
    set_active_monitor(monitor)
    finished = []

    async def report(directory):
        finished.append(directory)

    runtime.controller.finish_session = report

    async def poll(result, now):
        observation.update(result=result, now=now)
        await monitor.prepare_tick()
        monitor.tick()
        await asyncio.sleep(0)
        await runtime.controller.wait_finalized()

    await poll(TEAMS, 0)
    await poll(TEAMS, 1)
    prompt_id = monitor.pending_prompt()["prompt_id"]
    assert monitor.confirm_consent(prompt_id)

    async def start(owner=prompt_id):
        result = await runtime._start_engine(None, consent=(True, True),
                                             prompt={"prompt_id": owner} if owner else None)
        assert result.ok
        runtime.state.closing = True  # Real shutdown queue marker; transcription resumes next launch.
        for label in streams:
            bus.publish(label, np.full(1024, 0.1, dtype=np.float32), 0)
        runtime.state.recording.engine.pump(time.monotonic())
        return runtime.state.recording.engine

    try:
        yield runtime, monitor, poll, start, finished, prompt_id
    finally:
        await runtime.controller.stop()
        set_active_monitor(None)


async def test_release_finishes_prompt_recording_once_after_debounce(call):
    runtime, monitor, poll, start, finished, _ = call
    engine = await start()
    assert hub._call_or_recording_active() is False  # The running monitor must keep polling.
    await poll(EMPTY, 2)
    await poll(EMPTY, 3)
    assert engine.recording and finished == []
    for now in (4, 5, 6):
        await poll(EMPTY, now)
    assert not engine.recording and monitor.state == "idle"
    directory, = finished
    assert runtime.state.recording.engine is None
    assert all((directory / name).exists() for name in (
        "self.wav", "prospect.wav", "metadata.json", ".transcribe-pending"))


@pytest.mark.parametrize("remaining", ["us.zoom.xos", "com.apple.avconferenced"])
async def test_flapping_and_another_call_app_keep_recording(call, remaining):
    _, _, poll, start, finished, _ = call
    engine = await start()
    for result, now in [(EMPTY, 2), (TEAMS, 3), (EMPTY, 4), (TEAMS, 5)]:
        await poll(result, now)
    for now in range(6, 12):
        await poll(MicUsageOk((MicUser(200, remaining),)), now)
    assert engine.recording and finished == []


@pytest.mark.parametrize("owner", [None, "another-prompt"])
async def test_release_never_stops_manual_or_other_prompt_recording(call, owner, caplog):
    _, _, poll, start, finished, _ = call
    engine = await start(owner)
    with caplog.at_level("INFO"):
        for now in range(2, 6):
            await poll(EMPTY, now)
    assert engine.recording and finished == []
    assert sum("Call ended" in r.message and "prompt_mismatch" in r.message for r in caplog.records) == 1


@pytest.mark.parametrize("race", ["stop_first", "silence_first", "release_first", "none"])
async def test_stop_and_silence_release_races_finish_once(call, race, caplog, monkeypatch):
    runtime, _, poll, start, finished, prompt_id = call
    engine = await start() if race != "none" else None
    if race == "stop_first":
        assert (await runtime.controller.stop()).ok
    await poll(EMPTY, 2)
    if race in ("silence_first", "release_first"):
        # Exercise the actual silence deadline and release callbacks in both scheduling orders.
        pending = {"state": "pending"}
        monkeypatch.setattr("oncue.server.recording.SILENCE_ANSWER_S", 0)
        silence = asyncio.create_task(runtime.controller._silence_deadline(pending))
        if race == "silence_first":
            await asyncio.sleep(0)  # Let the deadline wake before the release task claims the engine.
        await asyncio.gather(runtime.stop_for_prompt(prompt_id, "video"), silence)
    else:
        await poll(EMPTY, 4)
    with caplog.at_level("INFO"):
        await runtime.stop_for_prompt(prompt_id, "video")
    assert len(finished) == (0 if engine is None else 1)
    assert runtime.state.recording.engine is None
    assert any("Call ended" in r.message for r in caplog.records)


@pytest.mark.parametrize("prompt_id", [None, "", {}, "unknown"])
async def test_invalid_callback_never_stops_a_recording(call, prompt_id, caplog):
    runtime, _, _, start, finished, _ = call
    engine = await start()
    with caplog.at_level("INFO"):
        await runtime.stop_for_prompt(prompt_id, "video")
        hub._make_autostart_monitor().on_call_ended(prompt_id, "video")
    assert engine.recording and finished == []
    assert sum("Call ended" in r.message for r in caplog.records) == 2
    assert "no recording handler" in caplog.text


async def test_lifespan_and_settings_restart_keep_the_finish_callback(call, monkeypatch):
    runtime, _, _, start, finished, prompt_id = call
    monkeypatch.setattr(hub, "start_pro_license_heartbeat", lambda: None)
    monkeypatch.setenv("AUTOSTART_MONITOR_ENABLED", "true")
    monkeypatch.setenv("NOTETAKER_AUTOSTART", "true")
    async with runtime.lifespan(None):
        monkeypatch.setenv("NOTETAKER_AUTOSTART", "false")
        await hub.restart_autostart()
        monkeypatch.setenv("NOTETAKER_AUTOSTART", "true")
        await hub.restart_autostart()
        await start()
        hub.get_active_monitor().on_call_ended(prompt_id, "video")
        await asyncio.sleep(0)
        await runtime.controller.wait_finalized()
        assert len(finished) == 1


async def test_stop_failure_is_logged_as_failure(call, monkeypatch, caplog):
    runtime, _, _, start, _, prompt_id = call
    engine = await start()

    def fail():
        raise OSError("cannot finish WAV")

    with monkeypatch.context() as patch:
        patch.setattr(engine, "stop", fail)
        await runtime.stop_for_prompt(prompt_id, "video")
    engine.stop()
    assert any(r.levelname == "ERROR" and "Call ended" in r.message and "cannot finish WAV" in r.message
               for r in caplog.records)


async def test_callback_failure_resets_once_and_remains_visible(call):
    _, monitor, poll, _, _, _ = call

    def fail(*_args):
        raise RuntimeError("finish callback failed")

    monitor.on_call_ended = fail
    await poll(EMPTY, 2)
    with pytest.raises(RuntimeError, match="finish callback failed"):
        await poll(EMPTY, 4)
    await poll(EMPTY, 5)
    assert monitor.state == "idle"
