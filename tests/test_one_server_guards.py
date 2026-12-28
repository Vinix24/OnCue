"""The one-server lock, the legacy guard and the 8780 grep (plan 3.3, P8)."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
from pathlib import Path

import pytest

from oncue.server import main as server_main
from oncue.server.instance_lock import AnotherServerRunningError, take_instance_lock
from oncue.server.legacy_guard import OldInstanceRunningError, refuse_if_old_instance_runs

ROOT = Path(__file__).resolve().parent.parent


def _write_run(data: Path, name: str, content: object) -> None:
    (data / "run").mkdir(parents=True, exist_ok=True)
    (data / "run" / name).write_text(content if isinstance(content, str) else json.dumps(content))


def _dead_pid() -> int:
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait()
    return proc.pid


@pytest.fixture()
def listener():
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    sock.listen(1)
    yield sock
    sock.close()


@pytest.fixture()
def other_live_pid():
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    yield proc.pid
    proc.terminate()
    proc.wait()


def _snapshot(path: Path) -> list[tuple[str, str]]:
    return sorted((str(p.relative_to(path)), p.read_text()) for p in path.rglob("*") if p.is_file())


@pytest.mark.parametrize("name", ["notetaker.json", "copilot.json"])
def test_a_live_old_instance_whose_port_answers_refuses_and_nothing_is_written(
    tmp_path: Path, listener: socket.socket, other_live_pid: int, name: str
) -> None:
    _write_run(tmp_path, name, {"pid": other_live_pid, "port": listener.getsockname()[1]})
    before = _snapshot(tmp_path)
    with pytest.raises(OldInstanceRunningError) as err:
        refuse_if_old_instance_runs(tmp_path)
    assert str(other_live_pid) in str(err.value) and "kill" in str(err.value)
    assert _snapshot(tmp_path) == before


def test_a_dead_pid_this_process_and_a_silent_port_are_ignored(tmp_path: Path, listener: socket.socket) -> None:
    port = listener.getsockname()[1]
    _write_run(tmp_path, "notetaker.json", {"pid": _dead_pid(), "port": port})
    _write_run(tmp_path, "copilot.json", {"pid": os.getpid(), "port": port})
    refuse_if_old_instance_runs(tmp_path)
    free = socket.socket()
    free.bind(("127.0.0.1", 0))
    free_port = free.getsockname()[1]
    free.close()
    _write_run(tmp_path, "copilot.json", {"pid": os.getppid(), "port": free_port})
    refuse_if_old_instance_runs(tmp_path)


@pytest.mark.parametrize(
    "content", ["", "not json", "[]", '{"pid": 1}', '{"pid": true, "port": 8780}', '{"pid": 1, "port": -3}']
)
def test_a_missing_or_malformed_run_file_is_not_an_old_instance(tmp_path: Path, content: str) -> None:
    refuse_if_old_instance_runs(tmp_path)  # absent
    _write_run(tmp_path, "notetaker.json", content)
    refuse_if_old_instance_runs(tmp_path)


def test_the_lock_refuses_a_second_holder_and_frees_on_close(tmp_path: Path) -> None:
    first = take_instance_lock(tmp_path)
    with pytest.raises(AnotherServerRunningError):
        take_instance_lock(tmp_path)
    first.close()
    take_instance_lock(tmp_path).close()


def test_a_second_server_that_cannot_take_the_lock_builds_no_app_and_runs_no_recovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import uvicorn

    from oncue.server import app as server_app

    monkeypatch.setattr("oncue.server.instance_lock.resolve_app_support", lambda: tmp_path)
    monkeypatch.setattr(server_main, "load_env", lambda: None)
    monkeypatch.setattr(server_main, "configure_logging", lambda **_k: tmp_path / "log")
    created: list[int] = []
    monkeypatch.setattr(server_app, "create_app", lambda **_k: created.append(1))
    monkeypatch.setattr(uvicorn, "run", lambda *a, **k: created.append(2))
    holder = take_instance_lock(tmp_path / "data")
    try:
        with pytest.raises(server_main.StartRefusedError, match="already running"):
            server_main.serve(["--port", "8761"])
        assert server_main.serve_or_report(["--port", "8761"]) == 1
    finally:
        holder.close()
    assert created == []  # no app, so no lifespan and no recovery
    assert "OnCue did not start: OnCue is already running" in capsys.readouterr().err


def test_a_live_old_instance_stops_serve_before_the_app_is_built(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, listener: socket.socket, other_live_pid: int
) -> None:
    from oncue.server import app as server_app

    monkeypatch.setattr("oncue.server.instance_lock.resolve_app_support", lambda: tmp_path)
    monkeypatch.setattr("oncue.server.legacy_guard.resolve_app_support", lambda: tmp_path)
    monkeypatch.setattr(server_main, "load_env", lambda: None)
    created: list[int] = []
    monkeypatch.setattr(server_app, "create_app", lambda **_k: created.append(1))
    _write_run(tmp_path / "data", "notetaker.json", {"pid": other_live_pid, "port": listener.getsockname()[1]})
    with pytest.raises(server_main.StartRefusedError):
        server_main.serve(["--port", "8761"])
    assert created == []


def test_no_import_of_the_removed_switch_modules() -> None:
    out = subprocess.run(
        ["git", "grep", "-n", "-E", r"^\s*(from|import) .*(app_switch|route_runtime)", "--", "src", "scripts", "tests"],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    assert out.stdout.replace("tests/test_one_server_guards.py", "").strip() == ""


GREP_ROOTS = ("src", "scripts", "dashboard", "config", "setup_app.py", ".env.example")


def test_the_old_port_appears_nowhere_in_the_shipped_tree() -> None:
    out = subprocess.run(["git", "grep", "-l", "8780", "--", *GREP_ROOTS], cwd=ROOT, capture_output=True, text=True)
    hits = {line for line in out.stdout.splitlines() if line}
    # native/oncue-bar belongs to the app-shell track and is not in these roots.
    assert hits == set(), f"8780 still named in: {sorted(hits)}"


def test_the_lock_is_held_during_uvicorn_run_and_released_after_serve_returns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import uvicorn

    monkeypatch.setattr("oncue.server.instance_lock.resolve_app_support", lambda: tmp_path)
    monkeypatch.setattr("oncue.server.legacy_guard.resolve_app_support", lambda: tmp_path)
    monkeypatch.setattr(server_main, "load_env", lambda: None)
    monkeypatch.setattr(server_main, "configure_logging", lambda **_k: tmp_path / "log")
    monkeypatch.setattr("oncue.server.app.create_app", lambda **_k: object())
    during: list[str] = []

    def run(*_a, **_k) -> None:
        with pytest.raises(AnotherServerRunningError):
            take_instance_lock(tmp_path / "data")
        during.append("refused")

    monkeypatch.setattr(uvicorn, "run", run)
    assert server_main.serve(["--port", "8761"]) == 0
    assert during == ["refused"]
    take_instance_lock(tmp_path / "data").close()  # released after serve returns
