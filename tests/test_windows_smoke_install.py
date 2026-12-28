"""Smoke-install helpers and workflow contract; the real install runs only on the Windows CI runner."""

import importlib.util
import json
import urllib.error
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("smoke_install", ROOT / "scripts/windows/smoke_install.py")
smoke = importlib.util.module_from_spec(spec)
spec.loader.exec_module(smoke)


def poll(fetch, **kwargs):
    now = [0.0]
    result = smoke.poll_status(fetch, 5, sleep=lambda s: now.__setitem__(0, now[0] + s), clock=lambda: now[0], **kwargs)
    return result, now[0]


def refuse():
    raise urllib.error.URLError("refused")


def test_inno_argument_lists():
    assert smoke.install_args("O.exe", "D", "L") == ["O.exe", "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART",
                                                     "/CURRENTUSER", "/DIR=D", "/LOG=L"]
    assert smoke.uninstall_args("app")[1:] == ["/VERYSILENT", "/SUPPRESSMSGBOXES"]
    assert [Path(a).name for a in smoke.launcher_args("app")] == ["pythonw.exe", "-B", "oncue_launcher.pyw"]


def test_status_accepted_and_rejected():
    assert smoke.check_status(200, '{"state": "idle"}') is None
    for code, body in [(500, '{"state": "idle"}'), (200, ""), (200, "[]"), (200, '{"state": null}'),
                       (200, '{"state": "idle", "extra": 1}')]:
        assert smoke.check_status(code, body)


def test_poll_succeeds_after_refused_connections():
    calls = []

    def fetch():
        calls.append(1)
        return refuse() if len(calls) < 3 else (200, json.dumps({"state": "idle"}))

    assert poll(fetch)[0] is None and len(calls) == 3


def test_poll_failures_are_reported():
    result, elapsed = poll(refuse)
    assert "no answer" in result and "after 5s" in result and elapsed >= 5
    assert "unexpected shape" in poll(lambda: (200, "[]"))[0]
    result, elapsed = poll(lambda: (200, "{}"), alive=lambda: False)
    assert "exited" in result and elapsed == 0


def test_read_port_precedence(tmp_path):
    assert smoke.read_port(tmp_path, {}) == 8760
    (tmp_path / ".env").write_text("WS_HUB_PORT=9123  # mine\n", encoding="utf-8")
    assert smoke.read_port(tmp_path, {}) == 9123
    assert smoke.read_port(tmp_path, {"WS_HUB_PORT": "9500"}) == 9500
    with pytest.raises(ValueError):
        smoke.read_port(tmp_path, {"WS_HUB_PORT": "abc"})


def test_uninstall_assertions_pass_and_fail(tmp_path):
    app, data = tmp_path / "app", tmp_path / "OnCue"
    app.mkdir()
    data.mkdir()
    (app / "pythonw.exe").write_text("x")
    owned = {Path("pythonw.exe")}
    (app / smoke.MARKER).write_text("kept")
    assert "remain" in smoke.check_uninstalled(app, owned, data, wait=0)[0]
    (app / "pythonw.exe").unlink()
    assert smoke.check_uninstalled(app, owned, data, wait=0) == []
    (app / smoke.MARKER).unlink()
    data.rmdir()
    problems = smoke.check_uninstalled(app, owned, data, wait=0)
    assert smoke.MARKER in problems[0] and "user-data" in problems[1]


def test_skip_switch_starts_no_download(tmp_path, monkeypatch):
    from oncue.core import model_download

    started = []
    thread = type("T", (), {"__init__": lambda self, **kw: started.append(kw), "start": lambda self: None})
    monkeypatch.setattr(model_download.threading, "Thread", thread)
    downloader = model_download.ModelDownloader(target=tmp_path / "model.bin")
    monkeypatch.setenv("ONCUE_SKIP_MODEL_DOWNLOAD", "1")
    downloader.ensure()
    assert started == [] and downloader.status()["state"] == "missing"
    monkeypatch.delenv("ONCUE_SKIP_MODEL_DOWNLOAD")
    downloader.ensure()
    assert len(started) == 1


def load_workflow(name):
    return yaml.safe_load((ROOT / ".github/workflows" / name).read_text(encoding="utf-8"))


@pytest.mark.parametrize("name, job, timeout", [
    ("windows-installer.yml", "installer", 30),
    ("windows-smoke.yml", "windows-smoke", 20),
])
def test_workflow_triggers_and_timeout(name, job, timeout):
    workflow = load_workflow(name)
    triggers = workflow.get("on", workflow.get(True))
    assert set(triggers) == {"schedule", "workflow_dispatch"}
    assert len(triggers["schedule"]) == 1
    minute, hour, day, month, weekday = triggers["schedule"][0]["cron"].split()
    assert 0 < int(minute) < 60 and 0 <= int(hour) < 7
    assert (day, month, weekday) == ("*", "*", "1")
    assert workflow["jobs"][job]["runs-on"] == "windows-latest"
    assert workflow["jobs"][job]["timeout-minutes"] == timeout
    assert workflow["concurrency"]["cancel-in-progress"] is True


def test_ci_has_no_windows_job():
    jobs = load_workflow("ci.yml")["jobs"]
    assert jobs and not [name for name, job in jobs.items() if "windows" in str(job["runs-on"])]
