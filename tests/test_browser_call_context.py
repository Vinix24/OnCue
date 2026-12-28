"""Browser window titles may name the autostart question; they never decide it."""

import logging
import subprocess
from functools import partial

import pytest

from oncue.audio.mic_trigger import MicTrigger
from oncue.audio.mic_usage import MicUsageOk, MicUser
from oncue.core import browser_call_context as bcc
from oncue.core.autostart_monitor import AutostartMonitorConfig, RuntimeAutostartMonitor
from oncue.wizard.steps import StepResult


@pytest.fixture(autouse=True)
def _reset_denial_log(monkeypatch):
    monkeypatch.setattr(bcc, "_denial_logged", False)


@pytest.mark.parametrize("title,service", [
    ("Meet - Weekly sync", "Google Meet"),
    ("Chat | Microsoft Teams", "Microsoft Teams"),
    ("Zoom Meeting", "Zoom"),
    ("Proton Meet - standup", "Proton Meet"),
    ("Inbox - Mail", None),
    (None, None),
])
def test_title_maps_to_service(title, service):
    assert bcc.service_for_title(title) == service


def test_unreadable_table_gives_none(tmp_path, caplog):
    bad = tmp_path / "services.yaml"
    bad.write_text("services: nope\n", encoding="utf-8")
    with caplog.at_level(logging.WARNING):
        assert bcc.service_for_title("Zoom Meeting", bad) is None
    assert "unreadable" in caplog.text


@pytest.mark.parametrize("browser,enabled", [("Chrome", False), ("Zoom", True), ("Firefox", True)])
def test_reader_not_called_when_off_or_not_a_scriptable_browser(browser, enabled):
    calls = []
    assert bcc.name_for_browser(browser, enabled=lambda: enabled, reader=calls.append) is None
    assert calls == []


def test_enabled_reader_names_service():
    assert bcc.name_for_browser("Chrome", enabled=lambda: True, reader=lambda b: "Meet - Sync") == "Google Meet"


def test_reader_raising_gives_none(monkeypatch):
    monkeypatch.delenv("AUTOSTART_NAME_FROM_BROWSER_TITLE", raising=False)
    assert bcc.autostart_name_from_browser_title() is False  # off by default
    assert bcc.name_for_browser("Chrome", enabled=lambda: True, reader=lambda b: 1 / 0) is None


def _run(monkeypatch, result):
    monkeypatch.setattr(bcc.sys, "platform", "darwin")

    def fake(cmd, **kwargs):
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(bcc.subprocess, "run", fake)


def test_reader_returns_title_and_none_off_macos(monkeypatch):
    _run(monkeypatch, subprocess.CompletedProcess([], 0, stdout="Meet - Sync\n", stderr=""))
    assert bcc.read_front_window_title("Google Chrome") == "Meet - Sync"
    monkeypatch.setattr(bcc.sys, "platform", "linux")
    assert bcc.read_front_window_title("Google Chrome") is None


@pytest.mark.parametrize("result", [
    subprocess.TimeoutExpired("osascript", 2),
    subprocess.CompletedProcess([], 1, stdout="", stderr="boom"),
    subprocess.CompletedProcess([], 0, stdout="  \n", stderr=""),
    OSError("no osascript"),
])
def test_reader_errors_give_none(monkeypatch, result):
    _run(monkeypatch, result)
    assert bcc.read_front_window_title("Safari") is None


def test_denial_gives_none_and_is_logged_once(monkeypatch, caplog):
    denied = subprocess.CompletedProcess([], 1, stdout="", stderr="execution error: Not authorized (-1743)")
    _run(monkeypatch, denied)
    with caplog.at_level(logging.WARNING):
        assert bcc.read_front_window_title("Safari") is None
        assert bcc.read_front_window_title("Safari") is None
    assert caplog.text.count("Automation permission") == 1


def _chrome_monitor(label_fn, prompts):
    now = [0.0]
    users = MicUsageOk((MicUser(100, "com.google.Chrome"),))

    def read():
        now[0] += 2
        return users

    trigger = MicTrigger(
        reader=read, clock=lambda: now[0], start_debounce_s=2, release_debounce_s=2,
        name_for_pid=lambda pid: "x", browser_label=label_fn,
    )
    monitor = RuntimeAutostartMonitor(
        config=AutostartMonitorConfig(debounce_arm_polls=1, debounce_disarm_polls=1),
        detect_fn=lambda c: trigger.detect_video(c),
        telephony_detect_fn=lambda c: trigger.detect_telephony(c),
        consent_arm_check=lambda: StepResult(ok=True, message="ok"),
        on_consent_required=lambda pid, process, source: prompts.append((process, source)),
        clock=lambda: now[0],
    )
    for _ in range(3):
        trigger.poll()
        monitor.tick()
    return monitor


def test_prompt_for_chrome_is_named_after_service():
    prompts = []
    _chrome_monitor(partial(bcc.name_for_browser, enabled=lambda: True, reader=lambda x: "Meet - Weekly sync"), prompts)
    assert prompts == [("Google Meet", "video")]


@pytest.mark.parametrize("label_fn", [lambda b: None, lambda b: 1 / 0, None])
def test_prompt_still_comes_without_a_name(label_fn):
    prompts = []
    _chrome_monitor(label_fn, prompts)
    assert prompts == [("Chrome", "video")]
