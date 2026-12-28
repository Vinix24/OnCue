"""Exercise the adapter and the real consent monitor with injected observations."""

import pytest

from oncue.audio.mic_trigger import MicObservationError, MicTrigger
from oncue.audio.mic_usage import MicUsageOk, MicUsageReadError, MicUsageUnavailable, MicUser
from oncue.core.autostart_monitor import AutostartMonitorConfig, RuntimeAutostartMonitor
from oncue.wizard.steps import StepResult


def users(*bundles):
    return MicUsageOk(tuple(MicUser(100 + i, bundle) for i, bundle in enumerate(bundles)))


TEAMS = users("com.microsoft.teams2")
EMPTY = users()


def stream(samples, **kwargs):
    observations = iter(samples)
    now = [0.0]

    def read():
        now[0], result = next(observations)
        if isinstance(result, Exception):
            raise result
        return result

    return MicTrigger(
        reader=read, clock=lambda: now[0], start_debounce_s=2, release_debounce_s=3,
        name_for_pid=kwargs.pop("name_for_pid", lambda pid: "unlisted"), **kwargs,
    )


def test_start_release_flapping_and_next_call():
    trigger = stream([(0, TEAMS), (1, EMPTY), (2, TEAMS), (4, TEAMS), (5, EMPTY),
                      (7, TEAMS), (8, EMPTY), (11, EMPTY), (12, EMPTY), (13, TEAMS), (15, TEAMS)])
    events = [event for _ in range(11) for event in trigger.poll()]
    assert [(e.kind, e.app, e.source) for e in events] == [
        ("started", "Microsoft Teams", "video"), ("ended", "Microsoft Teams", "video"),
        ("started", "Microsoft Teams", "video"),
    ]


def test_first_app_wins_and_stays_until_all_apps_release():
    both = users("us.zoom.xos", "com.microsoft.teams2")
    zoom = users("us.zoom.xos")
    trigger = stream([(0, both), (2, both), (3, zoom), (6, zoom), (7, zoom), (9, zoom), (10, both)])
    events = [event for _ in range(7) for event in trigger.poll()]
    assert [(e.kind, e.app) for e in events] == [
        ("started", "Microsoft Teams"),
    ]
    assert trigger.detect_video(()) == ("Microsoft Teams", None, ["Microsoft Teams"])


@pytest.mark.parametrize("bundle,app,source", [
    ("com.microsoft.teams2.helper", "Microsoft Teams", "video"),
    ("com.google.Chrome.helper", "Chrome", "browser"),
    ("com.apple.WebKit.GPU", "Safari", "browser"),
    ("org.mozilla.firefox", "Firefox", "browser"),
    ("com.microsoft.edgemac", "Edge", "browser"),
    ("company.thebrowser.Browser", "Arc", "browser"),
    ("com.brave.Browser", "Brave", "browser"),
    ("com.google.Chrome.app.ghbmnnjooekpmoecnnnilnnbdlolhkhi", "Google Meet", "video"),
    ("com.apple.avconferenced", "FaceTime", "phone"), ("", "FaceTime", "phone"),
])
def test_sources_and_real_monitor_contract(bundle, app, source, pro_feature_policy):
    observation = users(bundle)
    trigger = stream([(0, observation), (2, observation), (3, EMPTY), (6, EMPTY)],
                     name_for_pid=lambda pid: "avconferenced")
    monitor = RuntimeAutostartMonitor(
        config=AutostartMonitorConfig(debounce_arm_polls=1, debounce_disarm_polls=1),
        feature_policy=pro_feature_policy, detect_fn=trigger.detect_video,
        telephony_detect_fn=trigger.detect_telephony, clock=lambda: 0,
        consent_arm_check=lambda: StepResult(ok=True, message="enabled"),
    )
    assert trigger.poll() == []
    assert monitor.tick() == "idle"
    event, = trigger.poll()
    assert (event.kind, event.app, event.source) == ("started", app, source)
    assert monitor.tick() == "consent_pending"
    assert monitor.pending_prompt()["source"] == ("telephony" if source == "phone" else "video")
    assert monitor.pending_prompt()["process"] == app
    assert trigger.poll() == []
    assert monitor.tick() == "consent_pending"
    ended, = trigger.poll()
    assert (ended.kind, ended.app, ended.source) == ("ended", app, source)
    assert monitor.tick() == "idle"


@pytest.mark.parametrize("bad", [
    MicUsageReadError("read failed"), MicUsageUnavailable("unsupported"), OSError("read failed"),
    None, {}, "unknown", MicUsageOk(None), MicUsageOk({}), MicUsageOk((None,)),
    MicUsageOk((MicUser(100, None),)), MicUsageOk((MicUser(-1, "com.microsoft.teams2"),)),
])
def test_bad_reads_do_not_end_or_advance_release_and_log_once(bad, caplog):
    trigger = stream([(0, TEAMS), (2, TEAMS), (3, EMPTY), (4, bad), (100, bad),
                      (101, EMPTY), (104, EMPTY)])
    trigger.poll()
    assert len(trigger.poll()) == 1
    assert trigger.poll() == []
    for _ in range(2):
        assert trigger.poll() == []
        for detector in (trigger.detect_video, trigger.detect_telephony):
            with pytest.raises(MicObservationError):
                detector(())
    assert len([r for r in caplog.records if r.name == "oncue.audio.mic_trigger"]) == 1
    assert trigger.poll() == []  # the unread interval is not evidence of release
    assert trigger.detect_video(()) == ("Microsoft Teams", None, ["Microsoft Teams"])
    assert [e.kind for e in trigger.poll()] == ["ended"]


def test_error_cannot_complete_start_debounce(caplog):
    error = MicUsageReadError("failed")
    trigger = stream([(0, TEAMS), (1, error), (100, TEAMS), (102, TEAMS), (103, error)])
    for _ in range(3):
        assert trigger.poll() == []
    assert [e.kind for e in trigger.poll()] == ["started"]
    assert trigger.poll() == []
    assert len(caplog.records) == 2  # a recovered reader can report a new failure


def test_no_observation_is_not_absence_and_unlisted_apps_do_not_start():
    unknown = users("unlisted", "com.microsoft.teams20")
    trigger = stream([(0, EMPTY), (2, unknown), (4, unknown)])
    with pytest.raises(MicObservationError):
        trigger.detect_video(())
    assert [trigger.poll() for _ in range(3)] == [[], [], []]
    assert trigger.detect_video(()) == (None, None, [])


def test_failed_reads_do_not_refresh_the_monitors_prompt(pro_feature_policy):
    now = [0.0]
    error = MicUsageReadError("failed")
    trigger = stream([(0, TEAMS), (2, TEAMS), (3, error), (13, error)])
    monitor = RuntimeAutostartMonitor(
        config=AutostartMonitorConfig(debounce_arm_polls=1, debounce_disarm_polls=1),
        feature_policy=pro_feature_policy, detect_fn=trigger.detect_video,
        telephony_detect_fn=trigger.detect_telephony, clock=lambda: now[0],
        consent_arm_check=lambda: StepResult(ok=True, message="enabled"),
    )
    for timestamp, state in [(0, "idle"), (2, "consent_pending"), (3, "consent_pending"), (13, "idle")]:
        now[0] = timestamp
        assert [e.kind for e in trigger.poll()] == (["started"] if timestamp == 2 else [])
        assert monitor.tick() == state
    assert monitor.pending_prompt() is None


@pytest.mark.parametrize("value", [-1, float("nan"), float("inf")])
@pytest.mark.parametrize("field", ["start_debounce_s", "release_debounce_s"])
def test_invalid_debounce_is_rejected(field, value):
    with pytest.raises(ValueError, match="finite and non-negative"):
        MicTrigger(**{field: value, "release_debounce_s" if field == "start_debounce_s" else "start_debounce_s": 2})
