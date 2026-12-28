"""The source launcher opens the library and leaves bar supervision to the server. It runs
for real against a temporary repo root and temporary pid files, with fake
`open`/`osascript` on PATH and a fake server standing in for the real one."""

from __future__ import annotations

import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
LAUNCH = REPO / "scripts" / "launcher" / "oncue-launch.sh"

FAKE_SERVER = """\
import socket, sys, time
port = int(sys.argv[sys.argv.index("--port") + 1])
s = socket.socket()
s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
s.bind(("127.0.0.1", port))
s.listen(1)
time.sleep(300)
"""

FAKE_BAR = """\
#!/bin/bash
echo "$@" > "$(dirname "$0")/args.txt"
trap 'kill $! 2>/dev/null; exit 0' TERM
sleep 300 &
wait
"""


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def _wait_dead(pid: int, timeout: float = 10) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        if not _alive(pid):
            return True
        time.sleep(0.1)
    return False


class Env:
    def __init__(self, root: Path) -> None:
        self.repo = root / "repo"
        self.pids = root / "pids"
        self.fakebin = root / "fakebin"
        self.home = root / "home"
        self.port = _free_port()
        self.bar_dir = self.repo / "bin" / "OnCue Bar.app" / "Contents" / "MacOS"
        self.osascript_log = root / "osascript.log"
        self.open_log = root / "open.log"
        self.python_log = root / "python.log"
        for d in (self.pids, self.fakebin, self.home, self.repo / "scripts", self.repo / "src" / "oncue"):
            d.mkdir(parents=True)
        (self.repo / "src" / "oncue" / "__main__.py").write_text("")
        (self.repo / "fake_server.py").write_text(FAKE_SERVER)
        (self.repo / ".env").write_text(f"LANGUAGE=nl\nWS_HUB_PORT={self.port}\n")
        venv = self.repo / ".venv" / "bin"
        venv.mkdir(parents=True)
        python = venv / "python"
        python.write_text(
            f"#!/bin/bash\n"
            f'echo "$@" >> "{self.python_log}"\n'
            f'if [[ "$1" == "-m" ]]; then\n'
            f'  exec "{sys.executable}" fake_server.py --port {self.port}\n'
            f"fi\n"
            f'if [[ "$1" == "-c" ]]; then echo /dashboard/wizard/; exit 0; fi\n'
            f'exec "{sys.executable}" "$@"\n'
        )
        python.chmod(0o755)
        for name, body in (
            ("open", f'echo "$@" >> "{self.open_log}"'),
            ("osascript", f'echo "$@" >> "{self.osascript_log}"'),
        ):
            f = self.fakebin / name
            f.write_text(f"#!/bin/bash\n{body}\n")
            f.chmod(0o755)

    def install_bar(self) -> Path:
        self.bar_dir.mkdir(parents=True)
        bar = self.bar_dir / "OnCueBar"
        bar.write_text(FAKE_BAR)
        bar.chmod(0o755)
        return self.bar_dir / "args.txt"

    def run(
        self, script: Path, *args: str, stdin: str = "", env_extra: dict[str, str] | None = None
    ) -> subprocess.CompletedProcess:
        env = {
            **os.environ,
            "PATH": f"{self.fakebin}:{os.environ['PATH']}",
            "HOME": str(self.home),
            "ONCUE_REPO": str(self.repo),
            "ONCUE_PID_DIR": str(self.pids),
            **(env_extra or {}),
        }
        return subprocess.run(
            ["bash", str(script), *args], env=env, input=stdin, capture_output=True, text=True, timeout=90
        )

    def pid(self, name: str) -> int:
        return int((self.pids / f"oncue-launcher-{name}.pid").read_text())

    def stop_server(self) -> None:
        pid = self.pid("server")
        os.kill(pid, signal.SIGTERM)
        assert _wait_dead(pid)

    def notifications(self) -> int:
        if not self.osascript_log.exists():
            return 0
        return sum("opnamebalk" in line for line in self.osascript_log.read_text().splitlines())


@pytest.fixture
def env(tmp_path):
    e = Env(tmp_path)
    yield e
    # Only processes this test started: the pid files live in its own temp dir.
    for pid_file in e.pids.glob("*.pid"):
        text = pid_file.read_text().strip()
        if text.isdigit() and _alive(int(text)):
            os.kill(int(text), signal.SIGTERM)


@pytest.mark.parametrize("starter", [LAUNCH, LAUNCH.with_name("start-oncue.command")])
def test_source_starters_open_only_the_library_without_a_mode(env, starter):
    args = env.install_bar()
    result = env.run(starter)
    assert result.returncode == 0, result.stderr
    assert "OnCue gestart" in result.stdout
    assert env.python_log.read_text().splitlines() == ["-m oncue"]
    assert env.open_log.read_text().splitlines() == [f"http://127.0.0.1:{env.port}/"]
    assert _alive(env.pid("server"))
    assert not env.osascript_log.exists()
    # python -m oncue already supervises the bar, including BAR_HOTKEY.
    assert not args.exists()
    assert not (env.pids / "oncue-launcher-bar.pid").exists()


def test_second_start_opens_the_running_library_without_restarting(env):
    assert env.run(LAUNCH).returncode == 0
    pid = env.pid("server")
    result = env.run(LAUNCH)
    assert result.returncode == 0, result.stderr
    assert env.pid("server") == pid and _alive(pid)
    assert env.python_log.read_text().splitlines() == ["-m oncue"]
    assert env.open_log.read_text().splitlines() == [f"http://127.0.0.1:{env.port}/"] * 2
    assert not env.osascript_log.exists()


def test_other_repo_listener_is_left_running_and_blocks_start(env, tmp_path):
    other = subprocess.Popen([sys.executable, str(env.repo / "fake_server.py"), "--port", str(env.port)], cwd=tmp_path)
    try:
        end = time.time() + 10
        while time.time() < end:
            with socket.socket() as sock:
                if sock.connect_ex(("127.0.0.1", env.port)) == 0:
                    break
            time.sleep(0.1)
        else:
            pytest.fail("test listener did not start")
        result = env.run(LAUNCH)
        assert result.returncode == 1
        assert str(env.port) in result.stderr
        assert other.poll() is None
        assert not env.python_log.exists() and not env.open_log.exists()
    finally:
        other.terminate()
        other.wait(timeout=10)


@pytest.mark.parametrize("argument", ["record", "dashboard", "bogus"])
def test_removed_mode_arguments_are_rejected_without_starting(env, argument):
    result = env.run(LAUNCH, argument)
    assert result.returncode == 1
    assert "Usage:" in result.stderr
    assert not env.python_log.exists() and not env.open_log.exists()


def _dry_run(env: Env) -> dict[str, str]:
    run_env = {
        **os.environ,
        "HOME": str(env.home),
        "ONCUE_REPO": str(env.repo),
        "ONCUE_PID_DIR": str(env.pids),
        "ONCUE_LAUNCH_DRY_RUN": "1",
    }
    out = subprocess.run(
        ["bash", str(LAUNCH)], env=run_env, capture_output=True, text=True, timeout=30, check=True
    ).stdout
    return dict(line.split("=", 1) for line in out.splitlines() if "=" in line)


def test_library_uses_the_one_port_from_ws_hub_port(env) -> None:
    (env.repo / ".env").write_text("WS_HUB_PORT=8791  # the server\n")
    assert _dry_run(env)["PORT"] == "8791"


def test_dry_run_port_falls_back_to_8760_and_ignores_recorder_port(env) -> None:
    (env.repo / ".env").write_text("RECORDER_PORT=8791\n")
    assert _dry_run(env)["PORT"] == "8760"
    (env.repo / ".env").write_text("WS_HUB_PORT=abc\n")
    assert _dry_run(env)["PORT"] == "8760"


def test_repo_without_record_server_script_is_a_valid_install(env) -> None:
    assert not (env.repo / "scripts" / "record_server.py").exists()
    assert _dry_run(env)["REPO_ROOT"]


def test_launcher_script_names_no_second_server(env) -> None:
    text = LAUNCH.read_text()
    assert "record_server" not in text and "8780" not in text and "RECORD_PORT" not in text
