"""Automatic start for the notetaker: the microphone trigger and the question.

No real microphone, no real notification and no real port: mic_usage is
patched, osascript is never run, and the server runs through FastAPI's
TestClient. Every prompt is driven by an explicit clock so the 2 s debounce is
deterministic.
"""

# ruff: noqa: F811  (fixtures come from tests.one_server and are used as arguments)
from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
import yaml

from oncue.audio.mic_usage import MicUsageOk, MicUsageReadError, MicUser
from oncue.core import notetaker_autostart
from oncue.core.notetaker_autostart import (
    ASKED,
    CLEARED,
    NotetakerAutostartMonitor,
    identify_call_apps,
    process_name_for_pid,
)
from oncue.server import lifecycle
from oncue.server.recording import StartResult
from tests.one_server import FakeEngine
from tests.one_server import rs as one_server  # noqa: F401  (a fixture)

REPO_ROOT = Path(__file__).resolve().parent.parent


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def _users(*bundle_ids: str) -> MicUsageOk:
    return MicUsageOk(tuple(MicUser(pid=100 + i, bundle_id=b) for i, b in enumerate(bundle_ids)))


def _poll(monkeypatch, monitor, clock, result):
    monkeypatch.setattr(notetaker_autostart.mic_usage, "read_mic_users", lambda: result)
    events = monitor.tick()
    clock.advance(1.0)
    return events


@pytest.fixture
def mon():
    clock = Clock()
    return clock, NotetakerAutostartMonitor(clock=clock)


# --- the trigger ------------------------------------------------------------------------------


def test_question_after_two_seconds_and_only_once(monkeypatch, mon) -> None:
    clock, monitor = mon
    teams = _users("com.microsoft.teams2")
    assert _poll(monkeypatch, monitor, clock, teams) == []
    assert _poll(monkeypatch, monitor, clock, teams) == []
    events = _poll(monkeypatch, monitor, clock, teams)
    assert [e.kind for e in events] == [ASKED]
    assert events[0].prompt.app.name == "Microsoft Teams"
    assert _poll(monkeypatch, monitor, clock, teams) == []  # still one question


def test_no_question_for_a_short_use_or_an_open_app(monkeypatch, mon) -> None:
    clock, monitor = mon
    assert _poll(monkeypatch, monitor, clock, _users("us.zoom.xos")) == []  # short use
    for _ in range(4):
        assert _poll(monkeypatch, monitor, clock, MicUsageOk(())) == []  # listed app, only open
    assert monitor.pending is None


def test_flapping_gives_one_question_at_most(monkeypatch, mon) -> None:
    clock, monitor = mon
    teams = _users("com.microsoft.teams2")
    assert _poll(monkeypatch, monitor, clock, teams) == []
    assert _poll(monkeypatch, monitor, clock, MicUsageOk(())) == []
    assert _poll(monkeypatch, monitor, clock, teams) == []
    assert _poll(monkeypatch, monitor, clock, teams) == []
    assert [e.kind for e in _poll(monkeypatch, monitor, clock, teams)] == [ASKED]
    assert _poll(monkeypatch, monitor, clock, teams) == []


def test_release_before_the_answer_removes_the_question(monkeypatch, mon) -> None:
    clock, monitor = mon
    teams = _users("com.microsoft.teams2")
    _poll(monkeypatch, monitor, clock, teams)
    _poll(monkeypatch, monitor, clock, teams)
    assert [e.kind for e in _poll(monkeypatch, monitor, clock, teams)] == [ASKED]
    assert monitor.accept("other") is None and monitor.pending is not None  # unknown id changes nothing
    cleared = _poll(monkeypatch, monitor, clock, MicUsageOk(()))
    assert [e.kind for e in cleared] == [CLEARED] and cleared[0].outcome == "expired"
    assert monitor.pending is None


def test_no_suppresses_until_that_app_releases(monkeypatch, mon) -> None:
    clock, monitor = mon
    teams = _users("com.microsoft.teams2")
    _poll(monkeypatch, monitor, clock, teams)
    _poll(monkeypatch, monitor, clock, teams)
    prompt = _poll(monkeypatch, monitor, clock, teams)[0].prompt
    assert monitor.decline(prompt.prompt_id) == prompt
    assert _poll(monkeypatch, monitor, clock, teams) == []
    assert _poll(monkeypatch, monitor, clock, teams) == []
    assert _poll(monkeypatch, monitor, clock, MicUsageOk(())) == []  # released
    _poll(monkeypatch, monitor, clock, teams)  # debounce starts again
    _poll(monkeypatch, monitor, clock, teams)
    assert [e.kind for e in _poll(monkeypatch, monitor, clock, teams)] == [ASKED]


def test_two_apps_at_once_give_one_question_naming_the_first(monkeypatch, mon) -> None:
    clock, monitor = mon
    both = _users("us.zoom.xos", "com.microsoft.teams2")
    _poll(monkeypatch, monitor, clock, both)
    _poll(monkeypatch, monitor, clock, both)
    events = _poll(monkeypatch, monitor, clock, both)
    assert [e.kind for e in events] == [ASKED]
    assert events[0].prompt.app.name == "Microsoft Teams"  # first in CALL_APPS order


def test_read_error_is_not_an_observation_and_removes_the_question(monkeypatch, mon) -> None:
    clock, monitor = mon
    teams = _users("com.microsoft.teams2")
    _poll(monkeypatch, monitor, clock, teams)
    _poll(monkeypatch, monitor, clock, teams)
    assert [e.kind for e in _poll(monkeypatch, monitor, clock, teams)] == [ASKED]
    assert [e.kind for e in _poll(monkeypatch, monitor, clock, MicUsageReadError("ps failed"))] == [CLEARED]
    assert monitor.pending is None


def test_identify_matches_helper_bundles_and_executable_names(monkeypatch) -> None:
    assert [a.name for a in identify_call_apps([MicUser(1, "com.google.Chrome.helper")])] == ["Chrome"]
    assert [a.name for a in identify_call_apps([MicUser(2, "")], name_for_pid=lambda _p: "Safari")] == ["Safari"]
    assert [a.name for a in identify_call_apps([MicUser(3, "")], name_for_pid=lambda _p: "avconferenced")] == [
        "FaceTime"
    ]

    class Result:
        returncode, stdout = 1, ""

    monkeypatch.setattr(notetaker_autostart.subprocess, "run", lambda *a, **k: Result())
    assert process_name_for_pid(42) == ""


# --- the server: Yes, refused start, off by default -------------------------------------------


def _primed_monitor(prompt_id: str = "p1") -> NotetakerAutostartMonitor:
    clock = Clock()
    monitor = NotetakerAutostartMonitor(clock=clock, prompt_id_factory=lambda: prompt_id)
    monitor.observe(_users("com.microsoft.teams2"))
    clock.advance(2.0)
    assert [e.kind for e in monitor.observe(_users("com.microsoft.teams2"))] == [ASKED]
    return monitor


class _Downloading:
    def status(self) -> dict:
        return {"state": "downloading"}


# --- texts and the bar ------------------------------------------------------------------------


def _catalog(language: str) -> dict:
    return yaml.safe_load((REPO_ROOT / "config" / "i18n" / f"{language}.yaml").read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    "key",
    ["autostart_question", "autostart_record", "autostart_no", "autostart_notification", "autostart_save_failed"],
)
def test_autostart_keys_exist_in_en_and_nl(key: str) -> None:
    for language in ("en", "nl"):
        assert _catalog(language)["recorder"][key].strip(), (language, key)


def test_question_notification_and_button_texts() -> None:
    from oncue.core import i18n

    assert (
        i18n.t("recorder.autostart_question", lang="en", app="Zoom")
        == "Zoom detected. Record this call? Check that the others agree."
    )
    assert (
        i18n.t("recorder.autostart_question", lang="nl", app="Zoom")
        == "Zoom gedetecteerd. Dit gesprek opnemen? Controleer of de anderen akkoord zijn."
    )
    assert i18n.t("recorder.autostart_record", lang="en") == "Record"
    assert i18n.t("recorder.autostart_record", lang="nl") == "Opnemen"
    assert i18n.t("recorder.autostart_no", lang="en") == "No"
    assert i18n.t("recorder.autostart_no", lang="nl") == "Nee"
    assert "Open the bar" in i18n.t("recorder.autostart_notification", lang="en", app="Zoom")
    assert "Open het balkje" in i18n.t("recorder.autostart_notification", lang="nl", app="Zoom")
    assert i18n.t("recorder.autostart_save_failed", lang="en") == "OnCue could not save this step. Try again."
    assert (
        i18n.t("recorder.autostart_save_failed", lang="nl")
        == "OnCue kon deze stap niet vastleggen. Probeer het opnieuw."
    )


def test_bar_shows_the_question_and_answers_it() -> None:
    html = (REPO_ROOT / "dashboard" / "bar.html").read_text(encoding="utf-8")
    assert "msg.pending_consent" in html
    assert "consent_required" in html and "consent_resolved" in html
    assert "consent_failed" in html and "consent.error" in html
    assert 'answerConsent("yes")' in html and 'answerConsent("no")' in html
    for key in ("autostart_question", "autostart_layer_notes", "autostart_layer_assist", "autostart_no"):
        assert key in html


def test_a_start_without_a_mic_uses_the_saved_microphone(one_server, monkeypatch) -> None:
    seen: list[object] = []

    class _Engine(FakeEngine):
        def __init__(self, **kwargs) -> None:
            super().__init__(**kwargs)
            seen.append(kwargs["mic_device"])

    async def _build_only(factory, **_kw):
        factory(None)
        return StartResult("started", None)

    monkeypatch.setattr(lifecycle, "RecorderEngine", _Engine)
    monkeypatch.setattr(lifecycle, "configured_mic", lambda: 3)
    monkeypatch.setattr(one_server.runtime.controller, "start", _build_only)
    for msg in ({}, {"mic": 5}, {"mic": None}):
        asyncio.run(one_server.runtime.handle_start(msg))
    assert seen == [3, 5, None]
