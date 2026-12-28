"""Auto-arm picks the prospect audio source from the trigger.

A telephony-triggered auto-arm must capture the phone-call tap
(``prospect_source = "audiotee_call"``); a video-triggered one keeps the
configured source. The tests drive the real ``RuntimeAutostartMonitor`` built
by ``hub._make_autostart_monitor()`` through tick -> confirm_consent, with
scripted detectors, so the trigger really travels monitor -> hub callback ->
start-call config -> module audio config. Hermetic: no ``pgrep``, no call, no
audio devices.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
import wave
from pathlib import Path
from typing import Any

import pytest

from oncue.audio import recorder_engine, telephony_guard
from oncue.audio.calltap import CallTapStream
from oncue.audio.capture import AudioTeeStream, resolve_prospect_source
from oncue.audio.replay import ReplayAudioStream
from oncue.auth.license_format import FEATURE_AUTOSTART, FEATURE_CALLTAP
from oncue.core import consent, first_start
from oncue.core.audit_ledger import NDJSONAuditWriter
from oncue.core.autostart_monitor import (
    TRIGGER_TELEPHONY,
    TRIGGER_VIDEO,
    AutostartMonitorConfig,
    RuntimeAutostartMonitor,
)
from oncue.core.i18n import t
from oncue.modules.talk_time.__main__ import _load_audio_config as talk_time_audio_config
from oncue.modules.transcriber.__main__ import _load_audio_config as transcriber_audio_config
from oncue.server.app import create_app
from oncue.server.state import reset_state_for_tests
from oncue.websocket import hub, hub_core
from oncue.wizard.steps import StepResult


class _AllowAllExcept:
    """Feature policy stub: grants everything except the listed features."""

    def __init__(self, denied: frozenset[str] = frozenset()) -> None:
        self._denied = denied

    def allows(self, feature_id: str) -> bool:
        return feature_id not in self._denied


def _present(candidates: tuple[str, ...]) -> tuple[str, int, list[str]]:
    return "fake-process", 4242, ["fake-process"]


def _absent(candidates: tuple[str, ...]) -> tuple[None, None, list[str]]:
    return None, None, []


@pytest.fixture(autouse=True)
def _reset_hub_state(monkeypatch: pytest.MonkeyPatch):
    # Deterministic entitlements: the license on the test machine must not matter.
    monkeypatch.setattr(hub_core, "get_feature_policy", lambda: _AllowAllExcept())
    hub_core.reset_config_state()
    yield
    hub_core.reset_config_state()


@pytest.fixture()
def broadcasts(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, Any]]:
    sent: list[tuple[str, Any]] = []

    async def _fake_broadcast(channel: str, payload: Any) -> None:
        sent.append((channel, payload))

    monkeypatch.setattr(hub_core, "broadcast", _fake_broadcast)
    return sent


def _armed_monitor(trigger: str, policy: _AllowAllExcept, *, one_server: bool = False) -> RuntimeAutostartMonitor:
    """The hub's real monitor, with scripted detection, driven to the confirm tick."""
    monitor = hub._make_autostart_monitor(one_server=one_server)
    monitor.config = AutostartMonitorConfig(debounce_arm_polls=1)
    monitor.feature_policy = policy  # type: ignore[assignment]
    monitor.consent_arm_check = lambda: StepResult(ok=True, message="ok")
    monitor.detect_fn = _present if trigger == TRIGGER_VIDEO else _absent
    monitor.telephony_detect_fn = _present if trigger == TRIGGER_TELEPHONY else _absent
    monitor.tick()
    assert monitor.active_trigger == trigger
    return monitor


async def _confirm(monitor: RuntimeAutostartMonitor) -> None:
    assert monitor.confirm_consent(monitor._prompt_id or "no-open-prompt") is True
    await asyncio.sleep(0)


def test_build_config_telephony_trigger_sets_calltap_source() -> None:
    assert hub._build_autostart_call_config(TRIGGER_TELEPHONY)["prospect_source"] == "audiotee_call"


def test_build_config_video_and_unknown_trigger_do_not_override() -> None:
    assert "prospect_source" not in hub._build_autostart_call_config(TRIGGER_VIDEO)
    assert "prospect_source" not in hub._build_autostart_call_config(None)
    assert "prospect_source" not in hub._build_autostart_call_config()


async def test_telephony_trigger_arms_with_calltap_source(broadcasts) -> None:
    monitor = _armed_monitor(TRIGGER_TELEPHONY, _AllowAllExcept())

    await _confirm(monitor)

    config = hub_core.get_latest_config()
    assert config is not None
    assert config["prospect_source"] == "audiotee_call"
    assert hub_core.call_active() is True
    assert [b for b in broadcasts if b[0] == "config"] == [("config", {"type": "start_call", "config": config})]


async def test_video_trigger_arms_without_override(broadcasts) -> None:
    monitor = _armed_monitor(TRIGGER_VIDEO, _AllowAllExcept())

    await _confirm(monitor)

    config = hub_core.get_latest_config()
    assert config is not None
    assert "prospect_source" not in config
    assert hub_core.call_active() is True


async def test_telephony_without_calltap_falls_back_with_one_warning(
    broadcasts, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(hub_core, "get_feature_policy", lambda: _AllowAllExcept(frozenset({FEATURE_CALLTAP})))
    monitor = _armed_monitor(TRIGGER_TELEPHONY, _AllowAllExcept())

    with caplog.at_level(logging.WARNING, logger=hub.logger.name):
        await _confirm(monitor)

    config = hub_core.get_latest_config()
    assert config is not None
    assert "prospect_source" not in config
    assert hub_core.call_active() is True
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert FEATURE_CALLTAP in warnings[0].getMessage()


async def test_other_missing_entitlements_still_block(broadcasts, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hub_core, "missing_entitlements", lambda _config: ["some.feature"])
    monitor = _armed_monitor(TRIGGER_VIDEO, _AllowAllExcept())

    await _confirm(monitor)

    assert hub_core.get_latest_config() is None
    assert hub_core.call_active() is False
    assert [b for b in broadcasts if b[0] == "config"] == []


def test_confirm_consent_keeps_existing_one_argument_callback() -> None:
    seen: list[str] = []
    monitor = RuntimeAutostartMonitor(
        config=AutostartMonitorConfig(debounce_arm_polls=1),
        feature_policy=_AllowAllExcept(),  # type: ignore[arg-type]
        detect_fn=_absent,
        telephony_detect_fn=_present,
        consent_arm_check=lambda: StepResult(ok=True, message="ok"),
        on_session_arm=seen.append,
    )
    monitor.tick()

    assert monitor.confirm_consent(monitor._prompt_id or "no-open-prompt") is True
    assert seen == ["fake-process"]
    assert FEATURE_AUTOSTART  # entitlement id the monitor gates on is unchanged


@pytest.mark.parametrize(
    ("trigger", "expected"),
    [(TRIGGER_TELEPHONY, "audiotee_call"), (TRIGGER_VIDEO, "blackhole")],
)
async def test_per_call_source_reaches_module_audio_config(
    broadcasts, monkeypatch: pytest.MonkeyPatch, trigger: str, expected: str
) -> None:
    """Step 4: the per-call source wins over the env in both capture modules.

    ``PROSPECT_SOURCE`` is pinned to blackhole. The modules are spawned by
    ``_run_call`` after ``wait_for_start_call`` returns, i.e. after
    ``apply_start_call`` stored the config, so ``_load_audio_config()`` sees it.
    """
    monkeypatch.setenv("PROSPECT_SOURCE", "blackhole")
    monkeypatch.setattr("oncue.audio.capture.sys.platform", "darwin")
    monitor = _armed_monitor(trigger, _AllowAllExcept())

    await _confirm(monitor)

    assert transcriber_audio_config().prospect_source == expected
    assert talk_time_audio_config().prospect_source == expected
    assert resolve_prospect_source("blackhole", hub_core.get_latest_config(), platform="darwin") == expected


def _recorder_policy(monkeypatch: pytest.MonkeyPatch, policy: _AllowAllExcept) -> None:
    """Both names are bound at import time, so patch them where the recorder calls them."""
    monkeypatch.setattr(recorder_engine, "get_feature_policy", lambda: policy)
    monkeypatch.setattr(telephony_guard, "get_feature_policy", lambda: policy)


@pytest.fixture()
async def recording_app(tmp_path, monkeypatch):
    """Real start/stop, recorder and consent ledger; replay only the hardware microphone."""
    reset_state_for_tests()
    # Grant calltap through the policy the recorder resolves, not through the dev keys.
    _recorder_policy(monkeypatch, _AllowAllExcept())
    monkeypatch.setenv("CONSENT_TRACKING_ENABLED", "true")
    monkeypatch.setenv("CONSENT_TIER", "strict")
    monkeypatch.setenv("PROSPECT_SOURCE", "audiotee_call")  # manual/video must still ignore this
    monkeypatch.setattr(first_start, "default_path", lambda: tmp_path / "first_start.json")
    first_start.accept_privacy()
    first_start.mark_completed()
    writer = NDJSONAuditWriter(tmp_path / "consent.ndjson")
    monkeypatch.setattr(consent, "get_audit_writer", lambda: writer)
    microphone = tmp_path / "microphone.wav"
    with wave.open(str(microphone), "wb") as wav:
        wav.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        wav.writeframes(b"\x00\x20" * 1024)
    monkeypatch.setattr(recorder_engine, "MicStream", lambda config, device: ReplayAudioStream(microphone))
    app = create_app()
    runtime = app.state.runtime
    runtime.sessions_dir = tmp_path / "sessions"
    runtime.audiotee_path = str(tmp_path / "missing-audiotee")
    # Leave finished recordings pending, as at shutdown, without launching a transcription worker.
    runtime.state.closing = True
    yield app
    await runtime.shutdown()
    reset_state_for_tests()


async def _accept_recording_prompt(app, trigger):
    monitor = _armed_monitor(trigger, _AllowAllExcept(), one_server=True)
    prompt_id = monitor.pending_prompt()["prompt_id"]
    outcome = await app.state.start_from_prompt(monitor, prompt_id, "notes")
    assert (outcome.layer, outcome.reason) == ("notes", None)
    assert app.state.runtime.state.recording.prompt_id == prompt_id
    return app.state.runtime.state.recording.engine


@pytest.mark.parametrize(
    ("trigger", "source", "stream_type"),
    [(TRIGGER_TELEPHONY, "audiotee_call", CallTapStream), (TRIGGER_VIDEO, None, AudioTeeStream)],
)
async def test_one_server_prompt_source_reaches_real_recorder(
    recording_app, trigger, source, stream_type, tmp_path, monkeypatch
):
    if trigger == TRIGGER_TELEPHONY:
        monkeypatch.setenv("PROSPECT_SOURCE", "blackhole")
    engine = await _accept_recording_prompt(recording_app, trigger)
    assert engine.recording and engine._prospect_source == source
    assert isinstance(dict(engine._streams)["prospect"], stream_type)
    records = [json.loads(line) for line in (tmp_path / "consent.ndjson").read_text().splitlines()]
    assert len(records) == 1
    assert records[0]["consent_given"] is True
    assert records[0]["prompt_id"] == recording_app.state.runtime.state.recording.prompt_id
    assert "prospect_source" not in records[0]


async def test_one_server_manual_start_keeps_default_source(recording_app):
    runtime = recording_app.state.runtime
    await runtime.handle_start({"consent": {"asked": True, "given": True}})
    engine = runtime.state.recording.engine
    assert engine.recording and engine._prospect_source is None
    assert isinstance(dict(engine._streams)["prospect"], AudioTeeStream)
    assert runtime.state.recording.prompt_id is None


async def test_one_server_denied_calltap_warns_and_records_with_filtered_fallback(
    recording_app, monkeypatch, caplog
):
    _recorder_policy(monkeypatch, _AllowAllExcept(frozenset({FEATURE_CALLTAP})))
    with caplog.at_level(logging.WARNING):
        engine = await _accept_recording_prompt(recording_app, TRIGGER_TELEPHONY)
    assert engine._prospect_source == "audiotee_call" and engine.recording
    prospect = dict(engine._streams)["prospect"]
    assert isinstance(prospect, AudioTeeStream) and prospect._tap_all
    assert "avconferenced" in prospect._exclude_processes
    assert sum(r.getMessage() == t("audio.calltap_needs_pro") for r in caplog.records) == 1
    engine.pump(time.monotonic())
    stopped = await recording_app.state.runtime.controller.finalize()
    assert stopped.ok
    assert (stopped.session_dir / "self.wav").stat().st_size > 44


@pytest.mark.parametrize("next_start", [TRIGGER_VIDEO, "manual"])
async def test_one_server_phone_source_does_not_leak_into_next_recording(recording_app, next_start):
    runtime = recording_app.state.runtime
    phone = await _accept_recording_prompt(recording_app, TRIGGER_TELEPHONY)
    assert phone._prospect_source == "audiotee_call"
    assert (await runtime.controller.finalize()).ok
    if next_start == "manual":
        assert (await runtime.start_recording(None, consent=(True, True))).ok
        following = runtime.state.recording.engine
    else:
        following = await _accept_recording_prompt(recording_app, next_start)
    assert following is not phone and following._prospect_source is None
    assert isinstance(dict(following._streams)["prospect"], AudioTeeStream)
    assert Path(following.snapshot().directory) != Path(phone.snapshot().directory)
