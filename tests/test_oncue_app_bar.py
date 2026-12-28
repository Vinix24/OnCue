"""Standalone bar supervision, runtime diagnostics and shared app messages."""

from __future__ import annotations

import importlib.util
import os
import plistlib
import subprocess
from pathlib import Path

import pytest
import yaml

from oncue.server import lifecycle

ROOT = Path(__file__).resolve().parents[1]


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


launcher = _load("mac_app_main_bar_under_test", ROOT / "scripts" / "launcher" / "mac_app_main.py")

MACHO = b"\xcf\xfa\xed\xfe" + b"\0" * 12


def _bar(tmp_path: Path) -> Path:
    bar = tmp_path / "src" / "OnCue Bar.app"
    exe = bar / "Contents" / "MacOS" / "OnCueBar"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(MACHO)
    exe.chmod(0o755)
    (bar / "Contents" / "Info.plist").write_text("<plist/>")
    return bar


@pytest.fixture(autouse=True)
def _english(monkeypatch):
    monkeypatch.delenv("LANGUAGE", raising=False)
    monkeypatch.delenv("BAR_HOTKEY", raising=False)


# ---- start and stop -------------------------------------------------------------------------


class FakeProc:
    def __init__(self, running=True):
        self.running, self.terminated, self.killed = running, False, False
        self.waits: list = []

    def poll(self):
        return None if self.running else 0

    def terminate(self):
        self.terminated = True
        self.running = False

    def wait(self, timeout=None):
        self.waits.append(timeout)

    def kill(self):
        self.killed = True


@pytest.fixture()
def resources(tmp_path, monkeypatch):
    bar = _bar(tmp_path)
    monkeypatch.setattr(lifecycle, "resolve_app_path", lambda rel: tmp_path / "support" / rel)
    return bar


def _bar_for(resources, port=8760, env=None, popen=None) -> lifecycle.BarSupervisor:
    return lifecycle.BarSupervisor(resources / "Contents/MacOS/OnCueBar", port, env or {}, popen=popen)


def test_start_bar_passes_the_port(resources):
    calls = []
    bar = _bar_for(resources, 8781, popen=lambda cmd, **kw: calls.append(cmd) or FakeProc())
    bar.start()
    assert isinstance(bar.proc, FakeProc)
    assert calls[0][1:3] == ["--port", "8781"] and calls[0][0].endswith("OnCue Bar.app/Contents/MacOS/OnCueBar")


def test_start_bar_passes_its_own_pid_as_the_parent(resources):
    calls = []
    _bar_for(resources, popen=lambda cmd, **kw: calls.append(cmd)).start()
    assert calls[0][3:5] == ["--parent-pid", str(os.getpid())]
    assert calls[0][-1] == "--bar-only"


def test_start_bar_passes_a_configured_hotkey(resources):
    calls = []
    _bar_for(resources, env={"BAR_HOTKEY": " ctrl+option+x "}, popen=lambda cmd, **kw: calls.append(cmd)).start()
    assert calls[0][-2:] == ["--hotkey", "ctrl+option+x"] and "--bar-only" in calls[0]
    assert ["--parent-pid", str(os.getpid())] == calls[0][3:5]


def test_missing_bar_is_logged_and_not_fatal(tmp_path, caplog):
    resources = tmp_path / "missing/OnCue Bar.app"
    bar = _bar_for(resources, popen=lambda *a, **k: pytest.fail("started"))
    bar.start()
    assert bar.proc is None and "missing or not executable" in caplog.text


def test_launch_error_is_logged_and_not_fatal(resources, caplog):
    def boom(cmd, **kw):
        raise OSError("exec format error")

    bar = _bar_for(resources, popen=boom)
    bar.start()
    assert bar.proc is None and "exec format error" in caplog.text


def _stop(proc) -> None:
    bar = lifecycle.BarSupervisor(Path("/nonexistent"), 8760, {})
    bar.proc = proc
    bar.stop()


def test_stop_bar_terminates_and_never_raises(caplog):
    proc = FakeProc()
    _stop(proc)
    assert proc.terminated and not proc.killed
    _stop(None)
    _stop(FakeProc(running=False))

    stuck = FakeProc()
    stuck.wait = lambda timeout=None: (_ for _ in ()).throw(subprocess.TimeoutExpired("bar", 5))
    _stop(stuck)
    assert stuck.killed

    broken = FakeProc()
    broken.terminate = lambda: (_ for _ in ()).throw(OSError("gone"))
    _stop(broken)
    assert "gone" in caplog.text


# ---- one start, no mode and no re-exec ------------------------------------------------------------


def test_the_mode_machine_is_gone():
    for name in ("choose_mode", "route_for_speed", "reexec", "USER_SWITCH_ENV", "_load_record_server", "start_bar"):
        assert not hasattr(launcher, name), name
    source = (ROOT / "scripts" / "launcher" / "mac_app_main.py").read_text(encoding="utf-8")
    assert "ONCUE_APP_MODE" not in source and "app_switch" not in source and "execve" not in source


def test_main_runs_the_one_server_once_and_never_re_executes(monkeypatch):
    calls = []
    monkeypatch.setenv(launcher.SHELL_ENV, "1")
    monkeypatch.setattr(launcher, "run_for_shell", lambda: calls.append("run") or 0)
    monkeypatch.setattr(launcher.os, "execve", lambda *a: pytest.fail("must not re-execute"))
    assert launcher.main() == 0 and calls == ["run"]


def test_app_catalog_keys_match_in_both_languages():
    cats = {
        lang: yaml.safe_load((ROOT / "config" / "i18n" / f"{lang}.yaml").read_text(encoding="utf-8"))["app"]
        for lang in ("en", "nl")
    }
    assert set(cats["en"]) == set(cats["nl"])
    assert cats["en"]["switch_restart_failed"] and cats["nl"]["switch_restart_failed"]


def test_bar_quit_keys_exist_in_both_languages():
    cats = {
        lang: yaml.safe_load((ROOT / "config" / "i18n" / f"{lang}.yaml").read_text(encoding="utf-8"))["recorder"]
        for lang in ("en", "nl")
    }
    keys = {
        "bar_quit_recording_question",
        "bar_quit_status_unknown_question",
        "bar_quit_confirm",
        "bar_quit_cancel",
    }
    for lang, catalog in cats.items():
        assert keys <= set(catalog), lang
    assert cats["en"]["bar_quit_recording_question"] == "A recording is running. Finish it and quit OnCue?"
    assert cats["en"]["bar_quit_status_unknown_question"] == "Status unknown. Quit anyway?"
    assert cats["nl"]["bar_quit_recording_question"] == "Er loopt een opname. Afronden en OnCue afsluiten?"
    assert cats["nl"]["bar_quit_status_unknown_question"] == "Status onbekend. Toch afsluiten?"


def test_quit_questions_are_not_hard_coded_in_swift():
    core = ROOT / "native" / "oncue-bar" / "Sources" / "OnCueBarCore" / "QuitPlan.swift"
    main = ROOT / "native" / "oncue-bar" / "Sources" / "OnCueBar" / "main.swift"
    sources = core.read_text(encoding="utf-8") + main.read_text(encoding="utf-8")
    assert "Er loopt een opname. Afronden" not in sources
    assert "Status onbekend. Toch afsluiten?" not in sources
    assert "Afsluiten" not in sources and "Annuleren" not in sources


def test_catalog_lookups_restore_the_catalogue_override(tmp_path, monkeypatch):
    from oncue.core import i18n

    support = tmp_path / "support"
    support.mkdir()
    (support / "en.yaml").write_text("probe:\n  edited: from app support\n", encoding="utf-8")
    monkeypatch.setattr(i18n, "_CATALOG_DIR_OVERRIDE", None)
    before = i18n._catalog_dir()
    bundled = ROOT / "config" / "i18n"
    with i18n.catalog_dir(bundled):
        assert i18n.t("app.ok_label")
    assert i18n._CATALOG_DIR_OVERRIDE is None
    assert i18n._catalog_dir() == before

    i18n.set_catalog_dir(support)
    with i18n.catalog_dir(bundled):
        assert i18n.t("app.ok_label")
    assert i18n._catalog_dir() == support
    assert i18n.t("probe.edited") == "from app support"
    i18n.set_catalog_dir(None)


def test_catalog_dir_context_restores_after_an_error(tmp_path):
    from oncue.core import i18n

    with pytest.raises(RuntimeError):
        with i18n.catalog_dir(tmp_path):
            assert i18n._catalog_dir() == tmp_path
            raise RuntimeError("boom")
    assert i18n._CATALOG_DIR_OVERRIDE is None


def test_standalone_bar_plist_asks_for_the_bar_and_keeps_its_identity():
    script = (Path(__file__).resolve().parents[1] / "scripts" / "build_oncue_bar.sh").read_text()
    body = script[script.index("<?xml") : script.index("</plist>") + len("</plist>")]
    for name, value in {"$BUNDLE_ID": "id", "$version": "1", "$short_version": "1", "$MIN_MACOS": "14.2"}.items():
        body = body.replace(name, value)
    info = plistlib.loads(body.encode())
    assert info["LSEnvironment"] == {"ONCUE_BAR_ONLY": "1"}
    assert info["CFBundleExecutable"] == "OnCueBar" and info["CFBundleIdentifier"] == "id"
    assert info["CFBundleName"] == "OnCue Bar"
