"""Tests for the hub-side auto-arm wiring (``oncue.websocket.hub``).

Exercises the ``on_consent_required``/``on_session_arm`` closures built by
``hub._make_autostart_monitor()`` directly -- these are the glue between the
pure ``RuntimeAutostartMonitor`` state machine (see test_autostart_monitor.py)
and the real WebSocket hub broadcast/start-call machinery. Fully hermetic: no
real process detection, no real filesystem/consent-arm check.
"""

from __future__ import annotations

import asyncio
from functools import partial
from threading import Event
from typing import Any

import pytest
from fastapi.testclient import TestClient

from oncue.audio import mic_trigger, mic_usage
from oncue.audio.mic_usage import MicUsageOk, MicUsageReadError, MicUsageUnavailable, MicUser
from oncue.core import autostart_monitor as am
from oncue.core.autostart_monitor import AutostartMonitorConfig, RuntimeAutostartMonitor, set_active_monitor
from oncue.websocket import hub, hub_core
from oncue.wizard import detectors
from oncue.wizard.steps import StepResult


@pytest.fixture(autouse=True)
def _reset_hub_state():
    hub_core.reset_config_state()
    yield
    hub_core.reset_config_state()


class _Policy:
    def __init__(self, answer: Any) -> None:
        self.answer = answer

    def allows(self, _feature: str) -> Any:
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


@pytest.fixture(autouse=True)
def _licence_without_autostart(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(hub_core, "get_feature_policy", lambda: _Policy(False))


def test_build_autostart_call_config_uses_default_preset_and_fresh_consent() -> None:
    config = hub._build_autostart_call_config()

    assert config["preset_name"] == "sales"
    assert config["consent"] == {"asked": True, "given": True}


def test_make_autostart_monitor_returns_configured_monitor() -> None:
    monitor = hub._make_autostart_monitor()

    assert isinstance(monitor, RuntimeAutostartMonitor)
    assert monitor.on_consent_required is not None
    assert monitor.on_session_arm is not None


async def test_on_consent_required_broadcasts_system_event(monkeypatch: pytest.MonkeyPatch) -> None:
    broadcasts: list[tuple[str, Any]] = []

    async def _fake_broadcast(channel: str, payload: Any) -> None:
        broadcasts.append((channel, payload))

    monkeypatch.setattr(hub_core, "broadcast", _fake_broadcast)
    monitor = hub._make_autostart_monitor()

    monitor.on_consent_required("p1", "Google Chrome", "video")
    await asyncio.sleep(0)

    assert broadcasts == [
        (
            "system",
            {
                "type": "autostart_consent_required",
                "prompt_id": "p1",
                "process": "Google Chrome",
                "source": "video",
                "offered_layers": ["notes"],
            },
        )
    ]


async def test_on_consent_resolved_broadcasts_system_event(monkeypatch: pytest.MonkeyPatch) -> None:
    broadcasts: list[tuple[str, Any]] = []

    async def _fake_broadcast(channel: str, payload: Any) -> None:
        broadcasts.append((channel, payload))

    monkeypatch.setattr(hub_core, "broadcast", _fake_broadcast)
    monitor = hub._make_autostart_monitor()

    monitor.on_consent_resolved("p1", "expired")
    await asyncio.sleep(0)

    assert broadcasts == [("system", {"type": "consent_resolved", "prompt_id": "p1", "outcome": "expired"})]


async def test_yes_while_a_call_is_active_starts_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    broadcasts: list[tuple[str, Any]] = []

    async def _fake_broadcast(channel: str, payload: Any) -> None:
        broadcasts.append((channel, payload))

    monkeypatch.setattr(hub_core, "broadcast", _fake_broadcast)
    hub_core.apply_start_call({"preset_name": "manual"})
    monitor = hub._make_autostart_monitor()

    monitor.on_session_arm("Google Chrome")
    await asyncio.sleep(0)

    assert hub_core.get_latest_config() == {"preset_name": "manual"}
    assert broadcasts == []


async def test_on_session_arm_applies_start_call_and_broadcasts(monkeypatch: pytest.MonkeyPatch) -> None:
    broadcasts: list[tuple[str, Any]] = []

    async def _fake_broadcast(channel: str, payload: Any) -> None:
        broadcasts.append((channel, payload))

    monkeypatch.setattr(hub_core, "broadcast", _fake_broadcast)
    monitor = hub._make_autostart_monitor()

    monitor.on_session_arm("Google Chrome")
    await asyncio.sleep(0)

    config = hub_core.get_latest_config()
    assert config is not None
    assert config["preset_name"] == "sales"
    assert config["consent"] == {"asked": True, "given": True}
    assert hub_core.call_active() is True
    assert broadcasts == [("config", {"type": "start_call", "config": config})]


async def test_on_session_arm_blocked_by_missing_entitlements(monkeypatch: pytest.MonkeyPatch) -> None:
    broadcasts: list[tuple[str, Any]] = []

    async def _fake_broadcast(channel: str, payload: Any) -> None:
        broadcasts.append((channel, payload))

    monkeypatch.setattr(hub_core, "broadcast", _fake_broadcast)
    monkeypatch.setattr(hub_core, "missing_entitlements", lambda _config: ["some.feature"])
    monitor = hub._make_autostart_monitor()

    monitor.on_session_arm("Google Chrome")
    await asyncio.sleep(0)

    assert hub_core.get_latest_config() is None
    assert hub_core.call_active() is False
    assert broadcasts == []


class _AllowAll:
    def allows(self, _feature_id: str) -> bool:
        return True


def _snapshot_on_connect(client: TestClient) -> dict[str, Any]:
    with client.websocket_connect("/ws/system", headers={"origin": "http://localhost:8760"}) as ws:
        return ws.receive_json()


def test_system_channel_sends_the_open_prompt_on_connect_and_null_after_expiry(authed_client: TestClient) -> None:
    monitor = RuntimeAutostartMonitor(
        config=AutostartMonitorConfig(debounce_arm_polls=1),
        feature_policy=_AllowAll(),
        detect_fn=lambda _c: ("Google Chrome", 1, ["Google Chrome"]),
        telephony_detect_fn=lambda _c: (None, None, []),
        consent_arm_check=lambda: StepResult(ok=True, message="ok"),
    )
    monitor.tick()
    prompt_id = monitor._prompt_id
    set_active_monitor(monitor)
    try:
        first = _snapshot_on_connect(authed_client)
        second = _snapshot_on_connect(authed_client)
        monitor.withdraw_pending()
        after_expiry = _snapshot_on_connect(authed_client)
    finally:
        set_active_monitor(None)

    expected = {"prompt_id": prompt_id, "process": "Google Chrome", "source": "video", "offered_layers": ["notes"]}
    assert first == second == {"type": "consent_snapshot", "pending": expected}
    assert after_expiry == {"type": "consent_snapshot", "pending": None}


def test_system_channel_snapshot_is_null_without_a_monitor(authed_client: TestClient) -> None:
    set_active_monitor(None)

    assert _snapshot_on_connect(authed_client) == {"type": "consent_snapshot", "pending": None}


async def test_both_broadcasts_and_the_snapshot_carry_the_same_prompt_id(
    monkeypatch: pytest.MonkeyPatch, authed_client: TestClient
) -> None:
    broadcasts: list[tuple[str, Any]] = []

    async def _fake_broadcast(channel: str, payload: Any) -> None:
        broadcasts.append((channel, payload))

    monkeypatch.setattr(hub_core, "broadcast", _fake_broadcast)
    monitor = hub._make_autostart_monitor()
    monitor.config = AutostartMonitorConfig(debounce_arm_polls=1)
    monitor.feature_policy = _AllowAll()  # type: ignore[assignment]
    monitor.detect_fn = lambda _c: ("Google Chrome", 1, ["Google Chrome"])
    monitor.telephony_detect_fn = lambda _c: (None, None, [])
    monitor.consent_arm_check = lambda: StepResult(ok=True, message="ok")
    monitor.tick()
    prompt_id = monitor._prompt_id
    set_active_monitor(monitor)
    try:
        snapshot = _snapshot_on_connect(authed_client)
    finally:
        set_active_monitor(None)
    monitor.decline_consent(prompt_id or "")
    await asyncio.sleep(0)

    assert prompt_id
    assert snapshot["pending"]["prompt_id"] == prompt_id
    assert [p["prompt_id"] for _c, p in broadcasts] == [prompt_id, prompt_id]
    assert [p["type"] for _c, p in broadcasts] == ["autostart_consent_required", "consent_resolved"]


@pytest.mark.parametrize("flag", ["engine", "starting"])
def test_monitor_tick_is_skipped_while_a_recording_runs(flag: str) -> None:
    from oncue.server.state import get_state

    rec = get_state().recording
    assert hub._call_or_recording_active() is False
    setattr(rec, flag, object() if flag == "engine" else True)
    try:
        assert hub._call_or_recording_active() is True
    finally:
        setattr(rec, flag, None if flag == "engine" else False)


@pytest.mark.parametrize(
    ("answer", "expected"),
    [(True, ["notes", "notes_plus_assist"]), (False, ["notes"]), (None, ["notes"]), (RuntimeError("x"), ["notes"])],
)
def test_the_prompt_offers_notes_only_when_the_licence_lacks_autostart(
    monkeypatch: pytest.MonkeyPatch, answer: Any, expected: list[str]
) -> None:
    monkeypatch.setattr(hub_core, "live_coach_installed", lambda: True)
    monkeypatch.setattr(hub_core, "get_feature_policy", lambda: _Policy(answer))
    assert hub_core.offered_layers() == expected


@pytest.fixture
def microphone(monkeypatch):
    state = {"now": 0.0, "reads": 0, "result": MicUsageOk(())}

    def read():
        state["reads"] += 1
        return state["result"]

    trigger = partial(mic_trigger.MicTrigger, reader=read, clock=lambda: state["now"])
    monkeypatch.setattr(mic_trigger, "MicTrigger", trigger)
    monkeypatch.setattr(hub, "RuntimeAutostartMonitor", partial(RuntimeAutostartMonitor, feature_policy=_AllowAll(),
        clock=lambda: state["now"], consent_arm_check=lambda: StepResult(ok=True, message="ok")))
    monkeypatch.setattr("sys.platform", "darwin")
    monkeypatch.setattr(mic_usage, "mic_usage_available", lambda: True)
    monkeypatch.setenv("AUTOSTART_POLL_INTERVAL_S", "1")
    monkeypatch.setenv("NOTETAKER_AUTOSTART", "true")
    monkeypatch.setenv("AUTOSTART_MONITOR_ENABLED", "true")
    monkeypatch.setenv("AUTOSTART_DEBOUNCE_ARM_POLLS", "2")
    monkeypatch.setenv("AUTOSTART_DEBOUNCE_DISARM_POLLS", "2")
    monkeypatch.setattr("oncue.audio.capture._find_pid_exact", lambda name: 100 if name == "Google Chrome" else None)
    monkeypatch.setattr("oncue.audio.telephony_guard._find_pid", lambda name: 200)
    return state


@pytest.mark.parametrize("bundle,app,source", [
    ("com.google.Chrome", "Chrome", "video"), ("com.microsoft.teams2", "Microsoft Teams", "video"),
    ("com.apple.avconferenced", "FaceTime", "telephony"),])
async def test_mac_microphone_start_asks_once_until_release(monkeypatch, microphone, bundle, app, source):
    process = "Google Chrome" if app == "Chrome" else app
    monkeypatch.setattr("oncue.audio.capture._find_pid_exact", lambda name: 100 if name == process else None)
    questions = []

    async def broadcast(channel, payload):
        if payload["type"] == "autostart_consent_required":
            questions.append(payload)

    monkeypatch.setattr(hub_core, "broadcast", broadcast)
    monitor = hub._make_autostart_monitor(one_server=True)
    user = MicUser(100, bundle)
    for times, users, count in [(range(5), (), 0), (range(5, 10), (user,), 1),
                              (range(10, 15), (user,), 1), (range(15, 18), (), 1), (range(18, 21), (user,), 2)]:
        microphone["result"] = MicUsageOk(users)
        for now in times:
            microphone["now"] = now
            await monitor.prepare_tick()
            monitor.tick()
        await asyncio.sleep(0)
        assert len(questions) == count
        assert not hub_core.call_active()
        if times.start == 5:
            assert (questions[0]["process"], questions[0]["source"]) == (app, source)
            assert monitor.decline_consent(questions[0]["prompt_id"])
    assert microphone["reads"] == 21
    set_active_monitor(monitor)
    monkeypatch.setenv("NOTETAKER_AUTOSTART", "false")
    await hub.restart_autostart()
    assert hub.get_active_monitor() is monitor.pending_prompt() is None
    assert not monitor.confirm_consent(questions[-1]["prompt_id"])


@pytest.fixture
def mac_app(monkeypatch, microphone, tmp_path):
    """The app from the .dmg: no login agent, no .env, and the real consent check instead of a fixed yes."""
    monkeypatch.setattr(hub, "RuntimeAutostartMonitor",
        partial(RuntimeAutostartMonitor, feature_policy=_AllowAll(), clock=lambda: microphone["now"]))
    monkeypatch.setattr(detectors, "_AUTOSTART_PLIST_PATH", tmp_path / "new.plist")
    monkeypatch.setattr(detectors, "_OLD_AUTOSTART_PLIST_PATH", tmp_path / "old.plist")
    monkeypatch.chdir(tmp_path)
    for name in ("CONSENT_TRACKING_ENABLED", "CONSENT_TIER", "CONSENT_GATE_MODE"):
        monkeypatch.delenv(name, raising=False)
    microphone["result"] = MicUsageOk((MicUser(100, "com.google.Chrome"),))
    return microphone


async def _poll(monitor, microphone):
    for now in range(5):
        microphone["now"] = now
        await monitor.prepare_tick()
        monitor.tick()
    await asyncio.sleep(0)


async def test_the_mac_app_asks_without_a_login_agent(mac_app):
    monitor = hub._make_autostart_monitor(one_server=True)
    await _poll(monitor, mac_app)
    assert monitor.pending_prompt()["process"] == "Chrome"
    assert not hub_core.call_active()  # asking starts nothing


async def test_the_route_with_a_login_agent_still_needs_it(mac_app):
    monitor = hub._make_autostart_monitor()
    await _poll(monitor, mac_app)
    assert monitor.pending_prompt() is None


@pytest.mark.parametrize("name,value,error", [
    ("CONSENT_TRACKING_ENABLED", "false", "consent_tracking_disabled"), ("CONSENT_TIER", "off", "consent_tier_off")])
async def test_the_mac_app_asks_nothing_when_consent_is_off(monkeypatch, mac_app, name, value, error):
    monkeypatch.setenv(name, value)
    monitor = hub._make_autostart_monitor(one_server=True)
    await _poll(monitor, mac_app)
    assert monitor.pending_prompt() is None
    assert monitor.consent_arm_check().details["error"] == error


async def test_the_mac_app_does_not_look_when_the_setting_is_off(monkeypatch, mac_app):
    monkeypatch.setenv("NOTETAKER_AUTOSTART", "false")
    await hub.restart_autostart()
    assert hub.get_active_monitor() is None and mac_app["reads"] == 0


@pytest.mark.parametrize("platform,interval", [("win32", "1"), ("linux", "1"), ("darwin", "-1"),
    ("darwin", "nan"), ("darwin", "inf"), ("darwin", "bad")])
def test_platform_detectors_and_invalid_timing(monkeypatch, microphone, platform, interval):
    monkeypatch.setattr("sys.platform", platform)
    monkeypatch.setenv("AUTOSTART_POLL_INTERVAL_S", interval)
    if platform == "darwin":
        with pytest.raises(ValueError):
            hub._make_autostart_monitor()
    else:
        monitor = hub._make_autostart_monitor()
        assert (monitor.detect_fn, monitor.telephony_detect_fn) == (
            am.resolve_meeting_app_target, am.resolve_telephony_call_target)


@pytest.mark.parametrize("result", [
    MicUsageReadError("failed"), MicUsageUnavailable("unsupported"), None, {}, "unknown",
    MicUsageOk((MicUser(100, "com.google.Chrome"),)),])
async def test_mac_bad_reads_never_fall_back_to_process_presence(monkeypatch, microphone, result):
    microphone["result"] = result
    monitor = hub._make_autostart_monitor()
    if isinstance(result, MicUsageOk):
        microphone["now"] = None  # Invalid clock: exceptions outside the reader reach the awaiter.
        with pytest.raises(TypeError):
            await monitor.prepare_tick()
        return
    await monitor.prepare_tick()
    assert monitor.tick() == "idle"
    assert (monitor._last_observed, microphone["reads"]) == ({}, 1)


@pytest.mark.parametrize("initial", ["false", "true", "broken"])
def test_settings_control_the_running_monitor(monkeypatch, tmp_path, microphone, initial):
    from oncue.notetaker import settings_api
    from tests.one_server import BASE, GOOD_ORIGIN, build_one_server

    server = build_one_server(tmp_path, monkeypatch)
    monkeypatch.setenv("AUTOSTART_MONITOR_ENABLED", "true")
    monkeypatch.setattr("oncue.core.env_writer._default_env_path", lambda: tmp_path / ".env")
    monkeypatch.setattr(settings_api, "input_indices", lambda: set())
    monkeypatch.setenv("NOTETAKER_AUTOSTART", initial)
    with TestClient(server.app, base_url=BASE, client=("127.0.0.1", 50000)) as client:
        assert (hub.get_active_monitor() is not None) is (initial == "true")
        for enabled in (True, True, False, True, False):
            old_task = hub._autostart_monitor_task
            response = client.post("/api/settings/recording", json={"autostart": enabled}, headers=GOOD_ORIGIN)
            assert (response.status_code, hub.get_active_monitor() is not None) == (200, enabled)
            if old_task is not None:
                assert old_task.done() if not enabled else hub._autostart_monitor_task is old_task
        monkeypatch.setenv("AUTOSTART_MONITOR_ENABLED", "false")
        assert client.post("/api/settings/recording", json={"autostart": True}, headers=GOOD_ORIGIN).status_code == 200
        assert hub.get_active_monitor() is None


@pytest.mark.parametrize("stop", [hub.stop_services, hub.restart_autostart])
async def test_slow_microphone_tick_has_bounded_stop(monkeypatch, microphone, caplog, stop):
    entered, release, finished = asyncio.Event(), Event(), Event()
    loop = asyncio.get_running_loop()

    def read():
        loop.call_soon_threadsafe(entered.set)
        release.wait(3.5)
        finished.set()
        return MicUsageOk((MicUser(100, "com.google.Chrome"),))

    monkeypatch.setattr(mic_trigger, "MicTrigger", partial(mic_trigger.MicTrigger, reader=read))
    await hub.restart_autostart()
    task, monitor = hub._autostart_monitor_task, hub.get_active_monitor()
    started = loop.time()
    try:
        await entered.wait()
        monkeypatch.setenv("NOTETAKER_AUTOSTART", "false")
        await stop()
        assert loop.time() - started < 2.5
        assert (task.cancelled(), hub.get_active_monitor()) == (True, None)
        assert sum("2 seconds" in r.message for r in caplog.records) == 1
        await asyncio.wait_for(loop.shutdown_default_executor(), 0.1)
    finally:
        release.set()
        assert finished.wait(1)
        await hub.stop_services()
    assert (monitor.pending_prompt(), monitor._last_observed) == (None, {})


async def test_unavailable_microphone_disables_polling_once(monkeypatch, microphone, caplog):
    checks = []
    monkeypatch.setattr(mic_usage, "mic_usage_available", lambda: checks.append(True) or False)
    try:
        await hub.restart_autostart()
        await asyncio.sleep(0)
        assert hub._autostart_monitor_task is hub.get_active_monitor() is None
        assert (checks, microphone["reads"]) == ([True], 0)
        record, = caplog.records
        assert record.exc_info is None and "autostart by microphone use is not available on this Mac" in record.message
    finally:
        await hub.stop_services()
