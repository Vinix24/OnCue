"""The speed check in the .dmg app and the launcher: first start, routing, hand-set model, mlx repo.

No real whisper run and no download: backends, the downloader and osascript are fakes.
"""

from __future__ import annotations

import importlib.util
import json
import logging
import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from oncue.core import app_speed_check as asc
from oncue.core import setup_speed as ss
from oncue.core.config import TranscriberConfig
from oncue.core.env_writer import read_env_value
from tests.test_launcher_bar import LAUNCH, Env
from tests.test_setup_speed import TH, FakeBackend, _clip

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "mac_app_main_speed_under_test", ROOT / "scripts/launcher/mac_app_main.py"
)
launcher = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(launcher)


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for key in (
        "WHISPER_MODEL",
        "WHISPER_BACKEND",
        ss.SOURCE_KEY,
        ss.TOO_SLOW_KEY,
        "ONCUE_APP_MODE",
        "ONCUE_APP_USER_SWITCH",
        "ONCUE_LIVE_ANYWAY",
    ):
        monkeypatch.delenv(key, raising=False)


class FakeDownloader:
    def __init__(self, states: list[str], events: list | None = None) -> None:
        self.states = list(states)
        self.ensured = 0
        self.events = events

    def ensure(self) -> None:
        self.ensured += 1
        if self.events is not None:
            self.events.append("ensure")

    def status(self) -> dict:
        return {"state": self.states.pop(0) if len(self.states) > 1 else self.states[0]}


def _result(rtf: float = 0.3, tier: str = "fast", live_ok: bool = True):
    choice = ss.SpeedChoice(tier, "large-v3-turbo", live_ok)
    return lambda env_path=None, *, can_switch_model=True: (choice, ss.SpeedMeasurement(rtf, 12.0, 12.0 * rtf), "msg")


# 1. first start runs the check once and stores it ---------------------------------------------------------


def test_first_start_runs_the_check_once_and_stores_it_atomically(tmp_path):
    state, calls = tmp_path / "state" / "speed_check.json", []

    def runner(env_path=None, *, can_switch_model=True):
        calls.append(can_switch_model)
        return _result(0.7, "fast")(env_path, can_switch_model=can_switch_model)

    thread = asc.start_after_download(FakeDownloader(["downloading", "ready"]), state, runner=runner, poll_seconds=0.01)
    thread.join(timeout=10)
    assert calls == [False]  # the app never switches the model
    stored = json.loads(state.read_text())
    assert stored["status"] == "done" and stored["live_ok"] is True and stored["rtf"] == 0.7
    assert not list(state.parent.glob("*.tmp"))


def test_second_start_does_not_run_the_check(tmp_path):
    state = tmp_path / "speed_check.json"
    asc.write_state({"status": "done", "attempts": 1}, state)
    ran = []
    assert asc.start_after_download(FakeDownloader(["ready"]), state, runner=lambda *a, **k: ran.append(1)) is None
    assert asc.run_once(state, runner=lambda *a, **k: ran.append(1)) == "skipped"
    assert ran == []


def test_check_waits_for_the_download_and_stops_on_request(tmp_path):
    state, stop = tmp_path / "s.json", threading.Event()
    thread = asc.start_after_download(FakeDownloader(["failed"]), state, runner=_result(), stop=stop, poll_seconds=0.01)
    stop.set()
    thread.join(timeout=10)
    assert not thread.is_alive() and not state.exists()


def test_failed_check_is_stored_visible_and_retried_up_to_the_limit(tmp_path):
    state = tmp_path / "s.json"

    def boom(env_path=None, *, can_switch_model=True):
        raise ss.SpeedCheckError("no binary")

    for attempt in range(1, asc.MAX_ATTEMPTS + 1):
        assert asc.run_once(state, runner=boom) == "failed"
        stored = asc.read_state(state)
        assert stored["status"] == "failed" and stored["attempts"] == attempt and "no binary" in stored["detail"]
    assert asc.run_once(state, runner=boom) == "skipped"


@pytest.mark.parametrize("content", ["", "{", "[]", '{"version": 99, "status": "done"}', '{"version": 1}'])
def test_corrupt_or_foreign_state_means_the_check_runs_again(tmp_path, content):
    state = tmp_path / "s.json"
    state.write_text(content)
    assert asc.run_once(state, runner=_result()) == "done"
    assert asc.read_state(state)["status"] == "done"


def test_app_mode_keeps_the_bundled_model_in_the_medium_tier(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text("WHISPER_MODEL=large-v3-turbo\nWHISPER_MODEL_SOURCE=installer\n")
    monkeypatch.setattr(ss, "measure_realtime_factor", lambda: ss.SpeedMeasurement(0.7, 12.0, 8.4))
    monkeypatch.setattr(ss, "_ggml_present", lambda m: True)
    choice, _m, message = ss.run_speed_check(env, can_switch_model=False)
    assert choice.live_ok and choice.model == "large-v3-turbo"
    assert read_env_value("WHISPER_MODEL", env_path=env) == "large-v3-turbo"
    assert read_env_value(ss.TOO_SLOW_KEY, env_path=env) == "false" and "base" not in message
    slow = ss.SpeedMeasurement(2.0, 12.0, 24.0)
    monkeypatch.setattr(ss, "measure_realtime_factor", lambda: slow)
    ss.run_speed_check(env, can_switch_model=False)
    assert read_env_value(ss.TOO_SLOW_KEY, env_path=env) == "true"


# 3. the flag routes the start -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "slow"),
    [("true", True), ("TRUE", True), ("1", True), ("false", False), ("maybe", False), ("", False), (None, False)],
)
def test_flag_reader_only_accepts_a_positive_value(tmp_path, text, slow):
    env = tmp_path / ".env"
    env.write_text("" if text is None else f"{ss.TOO_SLOW_KEY}={text}\n")
    assert ss.live_transcription_too_slow(env) is slow
    assert ss.live_transcription_too_slow(tmp_path / "missing.env") is False


def test_the_speed_answer_is_no_longer_a_route_choice_at_app_start():
    assert not hasattr(launcher, "route_for_speed") and not hasattr(launcher, "choose_mode")


def test_run_starts_the_speed_check_after_the_download_call():
    source = (ROOT / "scripts/launcher/mac_app_main.py").read_text()
    assert source.index("downloader.ensure()") < source.index("start_after_download(downloader)")


# 3b. the shell runtime runs the check, at most once, after the model is there -------------------------------


def _no_app_support(monkeypatch):
    from oncue.core import paths, server_endpoint

    monkeypatch.setattr(paths, "ensure_app_support_tree", lambda: None)
    monkeypatch.setattr(paths, "seed_app_support_defaults", lambda: None)
    monkeypatch.setattr(server_endpoint, "remove_endpoint", lambda: None)
    monkeypatch.setattr(launcher, "announce_when_ready", lambda port: None)
    monkeypatch.setattr(launcher.signal, "signal", lambda *_a: None)


def _serve_spy(monkeypatch, events):
    from oncue.server import main as server_main

    monkeypatch.setattr(launcher, "_default_port", lambda: 9911)
    monkeypatch.setattr(launcher, "probe_port", lambda port: None)
    monkeypatch.setattr(server_main, "serve", lambda argv, **kw: events.append(("serve", argv, kw)) or 0)


def test_app_launch_starts_the_check_after_the_model_then_serves_one_port(monkeypatch):
    from oncue.core import model_download as md

    _no_app_support(monkeypatch)
    events = []
    downloader = FakeDownloader(["ready"], events)
    monkeypatch.setattr(md, "ModelDownloader", lambda: (events.append("downloader"), downloader)[1])
    monkeypatch.setattr(asc, "start_after_download", lambda d: events.append(("check", d.status()["state"])))
    _serve_spy(monkeypatch, events)

    assert launcher.run_for_shell({}) == 0
    assert events[:3] == ["downloader", "ensure", ("check", "ready")]
    name, argv, kw = events[3]
    assert (name, argv, kw["model_downloader"]) == ("serve", ["--port", "9911"], downloader)
    assert "bar_executable" not in kw  # the shell owns the bar
    assert "open_browser" not in kw  # the frozen app never opens a browser by itself


def test_app_launch_does_not_repeat_a_finished_check(monkeypatch, tmp_path):
    from oncue.core import model_download as md

    _no_app_support(monkeypatch)
    state = tmp_path / "speed_check.json"
    asc.write_state({"status": "done", "attempts": 1}, state)
    monkeypatch.setattr(asc, "state_path", lambda: state)
    ran = []
    monkeypatch.setattr(ss, "run_speed_check", lambda *a, **k: ran.append(1))
    downloader = FakeDownloader(["ready"])
    monkeypatch.setattr(md, "ModelDownloader", lambda: downloader)
    _serve_spy(monkeypatch, [])

    assert launcher.run_for_shell({}) == 0
    assert ran == []  # the stored "done" makes start_after_download return without a thread
    assert downloader.ensured == 1


def test_second_shell_runtime_reports_the_taken_port_and_starts_nothing(monkeypatch, capsys):
    from oncue.core import model_download as md
    from oncue.server import main as server_main

    _no_app_support(monkeypatch)
    monkeypatch.setattr(launcher, "_default_port", lambda: 9912)
    monkeypatch.setattr(launcher, "probe_port", lambda port: {"phase": "idle", "pid": "x"})
    monkeypatch.setattr(md, "ModelDownloader", lambda: pytest.fail("a download in the second launch"))
    monkeypatch.setattr(server_main, "serve", lambda *a, **k: pytest.fail("a second server"))

    assert launcher.run_for_shell({}) == 1
    assert capsys.readouterr().out == "ONCUE_PORT_TAKEN port=9912\n"


def test_both_start_modes_measure_at_most_once(tmp_path):
    state, barrier, calls = tmp_path / "speed_check.json", threading.Barrier(2), []

    def runner(env_path=None, *, can_switch_model=True):
        calls.append(can_switch_model)
        return ss.SpeedChoice("fast", "large-v3-turbo", True), ss.SpeedMeasurement(0.3, 12.0, 3.6), "msg"

    class ReadyAtTheSameTime:
        def status(self) -> dict:
            barrier.wait(timeout=10)
            return {"state": "ready"}

    threads = [
        asc.start_after_download(ReadyAtTheSameTime(), state, runner=runner, poll_seconds=0.01),
        asc.start_after_download(ReadyAtTheSameTime(), state, runner=runner, poll_seconds=0.01),
    ]
    for thread in threads:
        thread.join(timeout=10)
        assert not thread.is_alive()
    assert calls == [False]  # one mode measured; the other left the lock alone


def test_both_start_modes_use_one_attempt_when_the_check_fails(tmp_path):
    state, barrier, calls = tmp_path / "speed_check.json", threading.Barrier(2), []

    def boom(env_path=None, *, can_switch_model=True):
        calls.append(can_switch_model)
        raise ss.SpeedCheckError("no binary")

    class ReadyAtTheSameTime:
        def status(self) -> dict:
            barrier.wait(timeout=10)
            return {"state": "ready"}

    threads = [
        asc.start_after_download(ReadyAtTheSameTime(), state, runner=boom, poll_seconds=0.01),
        asc.start_after_download(ReadyAtTheSameTime(), state, runner=boom, poll_seconds=0.01),
    ]
    for thread in threads:
        thread.join(timeout=10)
        assert not thread.is_alive()
    assert calls == [False]  # the failure is retried on the next start, not a second time now
    stored = asc.read_state(state)
    assert stored["status"] == "failed" and stored["attempts"] == 1


@pytest.fixture
def launch_env(tmp_path):
    return Env(tmp_path)


def _dry(env: Env, text: str, **extra: str):
    (env.repo / ".env").write_text(text)
    run_env = {
        **os.environ,
        "HOME": str(env.home),
        "ONCUE_REPO": str(env.repo),
        "ONCUE_PID_DIR": str(env.pids),
        "ONCUE_LAUNCH_DRY_RUN": "1",
        **extra,
    }
    result = subprocess.run(["bash", str(LAUNCH)], env=run_env, capture_output=True, text=True, timeout=30)
    return result, dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)


@pytest.mark.parametrize("language", ["en", "nl"])
@pytest.mark.parametrize("speed", ["true", "false", "", "perhaps"])
@pytest.mark.parametrize("force_live", ["0", "1"])
def test_source_launcher_never_selects_a_mode_from_speed(launch_env, language, speed, force_live):
    result, out = _dry(
        launch_env, f"LANGUAGE={language}\nLIVE_TRANSCRIPTION_TOO_SLOW={speed}\n",
        ONCUE_LIVE_ANYWAY=force_live,
    )
    assert result.returncode == 0, result.stderr
    assert "MODE" not in out and result.stderr == ""
    assert out["PORT"] == "8760"


# 4. a hand-set default is not overwritten -----------------------------------------------------------------


def _apply(tmp_path, monkeypatch, text):
    monkeypatch.setattr(ss, "_ggml_present", lambda m: True)
    env = tmp_path / ".env"
    env.write_text(text)
    return ss.apply_choice(ss.decide(0.7, TH), env, "base"), env


@pytest.mark.parametrize(
    "text",
    [
        "WHISPER_MODEL=large-v3-turbo\n",  # default typed by hand: no installer marker
        "WHISPER_MODEL=large-v3-turbo\nWHISPER_MODEL_SOURCE=user\n",
        "WHISPER_MODEL=large-v3-turbo\nWHISPER_MODEL_SOURCE=\n",
        "WHISPER_MODEL=large-v3-turbo\nWHISPER_MODEL_SOURCE=nonsense\n",
        "WHISPER_MODEL=large-v3\nWHISPER_MODEL_SOURCE=installer\n",  # edited after the installer wrote it
        "WHISPER_MODEL=medium\nWHISPER_MODEL_SOURCE=speed_check\n",  # edited after the check wrote it
    ],
)
def test_hand_set_model_is_never_overwritten(tmp_path, monkeypatch, text):
    keys, env = _apply(tmp_path, monkeypatch, text)
    assert keys == ["setup_speed.kept_by_hand"]
    assert read_env_value("WHISPER_MODEL", env_path=env) == text.split("\n")[0].split("=")[1]


@pytest.mark.parametrize("text", ["WHISPER_MODEL=large-v3-turbo\nWHISPER_MODEL_SOURCE=installer\n", ""])
def test_installer_default_or_no_model_line_may_be_replaced_and_is_marked(tmp_path, monkeypatch, text):
    keys, env = _apply(tmp_path, monkeypatch, text)
    assert keys == ["setup_speed.medium"]
    assert read_env_value("WHISPER_MODEL", env_path=env) == "base"
    assert read_env_value(ss.SOURCE_KEY, env_path=env) == "speed_check"
    again, _ = ss.apply_choice(ss.decide(0.7, TH), env, "base"), None
    assert again == ["setup_speed.medium"]  # our own earlier choice stays ours


def test_example_env_ships_the_installer_marker():
    text = (ROOT / ".env.example").read_text()
    assert "\nWHISPER_MODEL=large-v3-turbo\n" in text and "\nWHISPER_MODEL_SOURCE=installer\n" in text


# 5. mlx measures the configured model; live transcriber honours it ---------------------------------------


def test_measurement_builds_the_backend_for_the_configured_mlx_repo(monkeypatch, tmp_path):
    monkeypatch.setenv("WHISPER_BACKEND", "mlx-whisper")
    monkeypatch.setenv("WHISPER_MODEL", "base")
    seen = []

    def fake_create(config):
        seen.append(config)
        return FakeBackend()

    monkeypatch.setattr("oncue.modules.transcriber.backends.create_backend", fake_create)
    monkeypatch.setattr(ss, "clip_paths", lambda: [_clip(tmp_path, "a.wav", 1.0)])
    ss.measure_realtime_factor()
    assert seen == [{"backend": "mlx-whisper", "model_repo": "mlx-community/whisper-base-mlx"}]


def test_measurement_rejects_an_unknown_model_instead_of_measuring_another(monkeypatch, tmp_path):
    monkeypatch.setenv("WHISPER_BACKEND", "mlx-whisper")
    monkeypatch.setenv("WHISPER_MODEL", "nope")
    monkeypatch.setattr(ss, "clip_paths", lambda: [_clip(tmp_path, "a.wav", 1.0)])
    with pytest.raises(ValueError, match="Unknown Whisper model"):
        ss.measure_realtime_factor()


def test_live_mlx_transcriber_passes_the_configured_repo():
    from oncue.modules.transcriber import __main__ as tmain

    config = TranscriberConfig(backend="mlx-whisper", model="medium")
    built = tmain._backend_config("direct", config)
    assert built["model_repo"] == "mlx-community/whisper-medium-mlx"
    assert "model_repo" not in tmain._backend_config("whisper.cpp", config)
    assert "model_repo" not in tmain._backend_config("direct", TranscriberConfig(backend="groq", model="nope"))


# 6. the clips the check measures are resolvable, and a missing one is not an attempt ---------------------


def _fake_bundle(tmp_path: Path, names=ss.CLIP_NAMES) -> Path:
    """A fake .app: Contents/MacOS/python plus Contents/Resources/scripts/benchmark_assets."""
    bundle = tmp_path / "OnCue.app"
    clips_dir = bundle / "Contents" / "Resources" / ss.CLIPS_RELATIVE
    clips_dir.mkdir(parents=True)
    for name in names:
        _clip(clips_dir, name, 0.1)
    executable = bundle / "Contents" / "MacOS" / "python"
    executable.parent.mkdir(parents=True)
    executable.touch()
    return executable


def test_clip_paths_resolve_inside_the_app_bundle(tmp_path, monkeypatch):
    executable = _fake_bundle(tmp_path)
    monkeypatch.setattr(sys, "frozen", "macosx_app", raising=False)
    monkeypatch.setattr(sys, "executable", str(executable))
    paths = ss.clip_paths()
    expected = tmp_path / "OnCue.app" / "Contents" / "Resources" / ss.CLIPS_RELATIVE
    assert [p.parent for p in paths] == [expected] * len(ss.CLIP_NAMES)
    assert [p.name for p in paths] == list(ss.CLIP_NAMES)
    assert all(p.is_file() for p in paths)


def test_clip_paths_resolve_in_the_repo_checkout():
    paths = ss.clip_paths()
    assert [p.name for p in paths] == list(ss.CLIP_NAMES)
    assert {p.parent for p in paths} == {ROOT / ss.CLIPS_RELATIVE}
    assert all(p.is_file() for p in paths)


def test_a_missing_clip_is_one_log_line_and_no_attempt(tmp_path, monkeypatch, caplog):
    state = tmp_path / "speed_check.json"
    asc.write_state({"status": "failed", "attempts": 1}, state)
    # No clips in this fake bundle: the real run_speed_check reaches clip_paths and stops there.
    monkeypatch.setattr(ss, "resolve_app_resource", lambda rel: tmp_path / "empty-bundle" / rel)
    caplog.set_level(logging.WARNING, logger="oncue.core.app_speed_check")
    for _ in range(asc.MAX_ATTEMPTS + 1):
        assert asc.run_once(state) == asc.RESULT_MISSING_CLIPS
    stored = asc.read_state(state)
    assert stored["status"] == "failed" and stored["attempts"] == 1  # nothing was added
    assert asc.should_run(stored) is True  # a repaired build still gets its tries
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == asc.MAX_ATTEMPTS + 1  # one plain line per run
    assert all(r.exc_info is None for r in caplog.records)  # no traceback
    assert "speed-check clips not found" in warnings[0].getMessage()
    assert "mock_00.wav" in warnings[0].getMessage()


def test_clip_resolution_names_every_missing_clip(tmp_path, monkeypatch):
    for name in ss.CLIP_NAMES[:-1]:
        _clip(tmp_path, name, 0.1)
    monkeypatch.setattr(ss, "resolve_app_resource", lambda rel: tmp_path)
    with pytest.raises(ss.MissingSpeedCheckClipsError, match="mock_03.wav"):
        ss.clip_paths()
    assert issubclass(ss.MissingSpeedCheckClipsError, ss.SpeedCheckError)  # still a check failure
