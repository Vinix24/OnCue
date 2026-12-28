"""The runtime branch the macOS shell starts: handshake, endpoint file and port choice (app-schil.md 2.1, 2.6)."""

from __future__ import annotations

import importlib.util
import io
import json
import os
import shutil
import socket
import subprocess
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

from oncue.core import paths, server_endpoint

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("mac_app_main_shell", ROOT / "scripts/launcher/mac_app_main.py")
launcher = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(launcher)


@pytest.fixture
def fake_server():
    """A real HTTP listener on a free temp port; the test sets the /status body it answers."""
    answer: dict = {"body": None}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            data = json.dumps(answer["body"]).encode()
            self.send_response(200 if self.path == "/status" else 404)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server.server_address[1], answer
    server.shutdown()
    server.server_close()


def test_ready_line_and_endpoint_file_once_this_process_answers_as_oncue(fake_server, tmp_path) -> None:
    port, answer = fake_server
    answer["body"] = {"app": "oncue", "phase": "idle", "pid": os.getpid()}
    out = io.StringIO()
    assert launcher.announce_when_ready(port, tmp_path, timeout=5, out=out) is True
    assert out.getvalue() == f"ONCUE_READY port={port}\n"
    assert server_endpoint.read_endpoint(tmp_path)["port"] == port


@pytest.mark.parametrize(
    "body",
    [
        {"phase": "idle", "pid": "self"},  # no app name: a foreign service
        {"app": "other", "phase": "idle", "pid": "self"},
        {"app": "oncue", "phase": "idle", "pid": "other"},  # another OnCue on the port, not this process
        "not an object",
    ],
)
def test_no_ready_line_and_no_file_without_the_exact_identity(fake_server, tmp_path, body) -> None:
    port, answer = fake_server
    if isinstance(body, dict):
        body = {**body, "pid": os.getpid() if body["pid"] == "self" else os.getpid() + 100000}
    answer["body"] = body
    out = io.StringIO()
    assert launcher.announce_when_ready(port, tmp_path, timeout=0.6, out=out) is False
    assert out.getvalue() == ""
    assert server_endpoint.read_endpoint(tmp_path) is None


def test_closed_ready_pipe_is_reported_not_raised(fake_server, tmp_path, capsys) -> None:
    class ClosedPipe:
        def write(self, _text) -> int:
            raise BrokenPipeError

        def flush(self) -> None:
            raise BrokenPipeError

    port, answer = fake_server
    answer["body"] = {"app": "oncue", "phase": "idle", "pid": os.getpid()}
    assert launcher.announce_when_ready(port, tmp_path, timeout=5, out=ClosedPipe()) is False
    assert "closed the ready pipe" in capsys.readouterr().err


def test_no_ready_line_when_nothing_listens(tmp_path) -> None:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    out = io.StringIO()
    assert launcher.announce_when_ready(port, tmp_path, timeout=0.6, out=out) is False
    assert out.getvalue() == ""


def test_port_is_the_pinned_one_or_the_configured_one() -> None:
    assert launcher.shell_port({"ONCUE_SERVER_PORT": "41234"}, lambda: 8780) == 41234
    assert launcher.shell_port({}, lambda: 45678) == 45678
    for bad in ("0", "70000", "abc", "-5"):
        with pytest.raises(SystemExit):
            launcher.shell_port({"ONCUE_SERVER_PORT": bad}, lambda: 8780)


def test_main_runs_the_shell_branch_without_speed_question_or_switch_marker(monkeypatch) -> None:
    monkeypatch.setenv("ONCUE_SHELL", "1")
    monkeypatch.setattr(launcher, "run_for_shell", lambda: 7)
    assert launcher.main() == 7


def test_taken_port_is_reported_to_the_shell_and_starts_nothing(monkeypatch, capsys) -> None:
    from oncue.server import main as server_main

    monkeypatch.setattr(paths, "ensure_app_support_tree", lambda: None)
    monkeypatch.setattr(paths, "seed_app_support_defaults", lambda: None)
    monkeypatch.setattr(launcher, "_default_port", lambda: 45679)
    monkeypatch.setattr(launcher, "probe_port", lambda port: "other")
    monkeypatch.setattr(webbrowser, "open", lambda *_a: pytest.fail("browser in shell mode"))
    monkeypatch.setattr(server_main, "serve", lambda *_a, **_k: pytest.fail("server started on a taken port"))
    assert launcher.run_for_shell({}) == 1
    assert capsys.readouterr().out == "ONCUE_PORT_TAKEN port=45679\n"


def test_shell_engine_serves_the_one_server_without_the_bar(monkeypatch) -> None:
    from oncue.core import app_speed_check, model_download
    from oncue.server import main as server_main

    calls = []
    monkeypatch.setattr(server_endpoint, "remove_endpoint", lambda: calls.append("endpoint removed"))
    monkeypatch.setattr(paths, "ensure_app_support_tree", lambda: None)
    monkeypatch.setattr(paths, "seed_app_support_defaults", lambda: None)
    monkeypatch.setattr(launcher, "probe_port", lambda port: None)
    monkeypatch.setattr(launcher, "announce_when_ready", lambda port: None)
    monkeypatch.setattr(launcher.signal, "signal", lambda *_a: None)
    monkeypatch.setattr(model_download, "ModelDownloader", lambda: SimpleNamespace(ensure=lambda: None))
    monkeypatch.setattr(app_speed_check, "start_after_download", lambda d: None)
    monkeypatch.setattr(server_main, "serve", lambda argv, **kw: calls.append((argv, sorted(kw))) or 0)
    assert launcher.run_for_shell({"ONCUE_SERVER_PORT": "45680"}) == 0
    assert calls == [(["--port", "45680"], ["model_downloader"]), "endpoint removed"]


def test_a_refused_start_is_one_parsable_line_for_the_shell(monkeypatch, capsys) -> None:
    from oncue.core import app_speed_check, model_download
    from oncue.server import main as server_main

    def refuse(*_a, **_k):
        raise server_main.StartRefusedError("OnCue is already running on this computer.")

    monkeypatch.setattr(server_endpoint, "remove_endpoint", lambda: None)
    monkeypatch.setattr(paths, "ensure_app_support_tree", lambda: None)
    monkeypatch.setattr(paths, "seed_app_support_defaults", lambda: None)
    monkeypatch.setattr(launcher, "probe_port", lambda port: None)
    monkeypatch.setattr(launcher, "announce_when_ready", lambda port: None)
    monkeypatch.setattr(launcher.signal, "signal", lambda *_a: None)
    monkeypatch.setattr(model_download, "ModelDownloader", lambda: SimpleNamespace(ensure=lambda: None))
    monkeypatch.setattr(app_speed_check, "start_after_download", lambda d: None)
    monkeypatch.setattr(server_main, "serve", refuse)
    assert launcher.run_for_shell({"ONCUE_SERVER_PORT": "45681"}) == 1
    assert capsys.readouterr().out == "ONCUE_START_REFUSED: OnCue is already running on this computer.\n"


@pytest.mark.parametrize("shell", [None, "", "0", "true", "unknown"])
def test_main_without_shell_refuses_and_starts_nothing(monkeypatch, capsys, shell) -> None:
    if shell is None:
        monkeypatch.delenv("ONCUE_SHELL", raising=False)
    else:
        monkeypatch.setenv("ONCUE_SHELL", shell)
    monkeypatch.setattr(launcher, "run_for_shell", lambda: pytest.fail("runtime started"))
    monkeypatch.setattr(paths, "ensure_app_support_tree", lambda: pytest.fail("app support created"))
    monkeypatch.setattr(webbrowser, "open", lambda *_a: pytest.fail("browser opened"))
    assert launcher.main() == 2
    output = capsys.readouterr()
    assert output.out == ""
    assert output.err == "Start OnCue from OnCue.app.\n"


def test_the_bar_supervisor_is_off_when_the_shell_owns_the_bar(monkeypatch) -> None:
    """ONCUE_SHELL=1 reaches ``serve`` without a bar executable, so the server creates no BarSupervisor (plan 2.9)."""
    from oncue.core import app_speed_check, model_download
    from oncue.server import main as server_main

    seen = {}
    monkeypatch.setenv("ONCUE_SHELL", "1")
    monkeypatch.setattr(paths, "ensure_app_support_tree", lambda: None)
    monkeypatch.setattr(paths, "seed_app_support_defaults", lambda: None)
    monkeypatch.setattr(launcher, "probe_port", lambda port: None)
    monkeypatch.setattr(launcher, "announce_when_ready", lambda port: None)
    monkeypatch.setattr(launcher.signal, "signal", lambda *_a: None)
    monkeypatch.setattr(server_endpoint, "remove_endpoint", lambda: None)
    monkeypatch.setattr(model_download, "ModelDownloader", lambda: SimpleNamespace(ensure=lambda: None))
    monkeypatch.setattr(app_speed_check, "start_after_download", lambda d: None)
    monkeypatch.setattr(server_main, "serve", lambda argv, **kw: seen.update(kw) or 0)
    assert launcher.main() == 0
    assert seen.get("bar_executable") is None


def test_generated_source_launcher_has_no_mode_question(tmp_path) -> None:
    build = ROOT / "scripts/launcher/build_app.sh"
    source = build.read_text().split("<<'APPLESCRIPT'\n", 1)[1].split("\nAPPLESCRIPT", 1)[0]
    if shutil.which("osacompile") and shutil.which("osadecompile"):
        shutil.copy2(build, tmp_path / build.name)
        result = subprocess.run(["bash", str(tmp_path / build.name)], capture_output=True, text=True, timeout=60)
        assert result.returncode == 0, result.stderr
        compiled = tmp_path / "Start OnCue.app/Contents/Resources/Scripts/main.scpt"
        source = subprocess.run(
            ["osadecompile", str(compiled)], capture_output=True, text=True, check=True, timeout=30
        ).stdout
    for removed in ("display dialog", "launchMode", "Record and transcribe", "Live coach"):
        assert removed not in source
    assert 'do shell script "bash " & quoted form of launcherScript\n' in source
    assert "choose folder" in source and "ONCUE_REPO" in source
    launch = (ROOT / "scripts/launcher/oncue-launch.sh").read_text()
    assert 'nohup .venv/bin/python -m oncue > "$LOG_FILE" 2>&1 &' in launch
