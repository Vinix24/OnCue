"""scripts/smoke_app.sh against a tiny fake .app whose executable is a shell script."""

from __future__ import annotations

import json
import os
import plistlib
import re
import signal
import socket
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from tests.test_shell_app import built_shell as built_shell
from tests.test_shell_app import pieces as pieces

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "smoke_app.sh"

SERVER = """\
import sys, time
# Before the imports and the bind: app.log then shows how far a failed start got.
print(f"fake server starting at {time.time():.3f}", file=sys.stderr, flush=True)
import http.server, os, threading
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        status = '{"phase": "idle", "pid": %d, "coach": {"on": false}, "silence_prompt": null}' % os.getpid()
        body = status.encode() if self.path == "/status" else b"<html>recorder</html>"
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
    def log_message(self, *a):
        pass
import socketserver
class Server(http.server.HTTPServer):
    # HTTPServer.server_bind() resolves the bound address with socket.getfqdn(), a
    # reverse DNS lookup. On a GitHub-hosted macOS runner that lookup stalls for
    # longer than the smoke timeout, while the socket is already bound but not yet
    # listening, so a connect times out instead of being refused. Nothing here uses
    # the resolved name, so bind and listen without the lookup.
    def server_bind(self):
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]
srv = Server(("127.0.0.1", int(os.environ["WS_HUB_PORT"])), H)
print(f"fake server listening on 127.0.0.1:{os.environ['WS_HUB_PORT']}", file=sys.stderr, flush=True)
threading.Timer(25, srv.shutdown).start()
srv.serve_forever()
"""


# Tests whose fake app detaches its listener on purpose: that orphan is outside the app's process
# tree, so the smoke cannot stop it. The cleanup below still kills it, but does not count it as a leak.
_DETACHING_TESTS = {
    "test_listener_that_is_not_the_child_fails",
    "test_work_folder_is_removed_after_a_failure_and_the_log_is_shown",
}


def _processes_of(folder: Path) -> list[int]:
    """PIDs whose command line names this test's own folder (never a broad pattern)."""
    listing = subprocess.run(["ps", "-axo", "pid=,command="], capture_output=True, text=True, check=True).stdout
    needles = {str(folder), str(folder.resolve())}
    found = []
    for line in listing.splitlines():
        pid_text, _, command = line.strip().partition(" ")
        if pid_text.isdigit() and int(pid_text) != os.getpid() and any(n in command for n in needles):
            found.append(int(pid_text))
    return found


def _kill_all(pids: list[int]) -> None:
    for pid in pids:
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            continue  # already gone


@pytest.fixture(autouse=True)
def no_process_left_from_the_scratch_folder(request: pytest.FixtureRequest, tmp_path: Path):
    """Kill whatever still runs from the test's tmp_path, then fail the test if anything did."""
    try:
        yield
    finally:
        left = _processes_of(tmp_path)
        _kill_all(left)
        if left and request.node.originalname not in _DETACHING_TESTS:
            pytest.fail(f"processes left running from {tmp_path}: {left}", pytrace=False)


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _fake_app(tmp_path: Path, *, detached: bool, server_source: str = SERVER) -> Path:
    server = tmp_path / "server.py"
    server.write_text(server_source, encoding="utf-8")
    app = tmp_path / "Fake.app"
    macos = app / "Contents" / "MacOS"
    macos.mkdir(parents=True)
    exe = macos / "fake"
    if detached:
        # The listener is a double-forked orphan: it is not a descendant of the app process.
        body = f'( "{sys.executable}" "{server}" >/dev/null 2>&1 & )\nsleep 20\n'
    else:
        body = f'exec "{sys.executable}" "{server}"\n'
    exe.write_text("#!/bin/bash\n" + body, encoding="utf-8")
    exe.chmod(0o755)
    return app


def _run(
    app: Path,
    port: int,
    tmpdir: Path | None = None,
    keep: bool = False,
    *,
    transcribe: str = "0",
    model: Path | None = None,
    transcribe_timeout: str = "15",
) -> subprocess.CompletedProcess[str]:
    env = {
        "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
        "SMOKE_REQUIRE_SHELL": "0",  # isolate the stage under test
        "SMOKE_PORT": str(port),
        "SMOKE_TIMEOUT": "15",
        # Transcription is off by default here: most cases are about the server or the
        # return code, and the planted-session wait would only delay their failure.
        "SMOKE_TRANSCRIBE": transcribe,
    }
    if tmpdir is not None:
        env["TMPDIR"] = str(tmpdir)
    if keep:
        env["SMOKE_KEEP"] = "1"
    if model is not None:
        env["SMOKE_MODEL"] = str(model)
    if transcribe != "0":
        env["SMOKE_TRANSCRIBE_TIMEOUT"] = transcribe_timeout
    return subprocess.run(
        ["bash", str(SCRIPT), str(app), "15"], capture_output=True, text=True, env=env, timeout=120, check=False
    )


def test_fake_server_binds_without_resolving_the_bound_address(tmp_path: Path) -> None:
    """http.server.HTTPServer.server_bind() calls socket.getfqdn(), a reverse DNS
    lookup that on a GitHub-hosted macOS runner stalls past the smoke timeout: the
    socket is bound but not yet listening, so the connect times out (curl 28) instead
    of being refused. The fake server must bind without that lookup."""
    server = tmp_path / "server.py"
    server.write_text(SERVER, encoding="utf-8")
    probe = tmp_path / "probe.py"
    probe.write_text(
        "import runpy, socket, sys\n"
        "def refuse(host):\n"
        "    sys.stderr.write(f'getfqdn called for {host!r}\\n')\n"
        "    raise SystemExit(3)\n"
        "socket.getfqdn = refuse\n"
        "runpy.run_path(sys.argv[1], run_name='__main__')\n",
        encoding="utf-8",
    )
    env = {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "WS_HUB_PORT": str(_free_port())}
    try:
        result = subprocess.run(
            [sys.executable, str(probe), str(server)],
            capture_output=True,
            text=True,
            env=env,
            timeout=10,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        stderr = exc.stderr or ""
        if isinstance(stderr, bytes):
            stderr = stderr.decode("utf-8", "replace")
    else:
        pytest.fail(f"the fake server stopped before serving (getfqdn?) instead of starting: {result.stderr}")
    assert "fake server listening" in stderr
    assert "getfqdn called" not in stderr


@pytest.mark.skipif(sys.platform != "darwin", reason="smoke_app.sh targets macOS")
def test_normal_case_passes(tmp_path: Path) -> None:
    result = _run(_fake_app(tmp_path, detached=False), _free_port())
    assert result.returncode == 0, result.stderr
    assert "PASS:" in result.stdout


@pytest.mark.skipif(sys.platform != "darwin", reason="smoke_app.sh targets macOS")
def test_a_second_listening_port_of_the_app_fails(tmp_path: Path) -> None:
    extra = "import socket as _s\n_old = _s.socket()\n_old.bind(('127.0.0.1', 0))\n_old.listen()\n"
    source = SERVER.replace("srv.serve_forever()", extra + "srv.serve_forever()")
    result = _run(_fake_app(tmp_path, detached=False, server_source=source), _free_port())
    assert result.returncode == 1
    assert "instead of only" in result.stderr


@pytest.mark.skipif(sys.platform != "darwin", reason="smoke_app.sh targets macOS")
def test_status_without_the_coach_fields_fails(tmp_path: Path) -> None:
    source = SERVER.replace(', "coach": {"on": false}, "silence_prompt": null', "")
    result = _run(_fake_app(tmp_path, detached=False, server_source=source), _free_port())
    assert result.returncode == 1
    assert "/status has no coach" in result.stderr


@pytest.mark.skipif(sys.platform != "darwin", reason="smoke_app.sh targets macOS")
def test_occupied_port_fails_before_launch(tmp_path: Path) -> None:
    app = _fake_app(tmp_path, detached=False)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        port = sock.getsockname()[1]
        result = _run(app, port)
    assert result.returncode == 1
    assert f"FAIL: port {port} is already in use" in result.stderr
    assert "Starting" not in result.stdout


@pytest.mark.skipif(sys.platform != "darwin", reason="smoke_app.sh targets macOS")
def test_listener_that_is_not_the_child_fails(tmp_path: Path) -> None:
    result = _run(_fake_app(tmp_path, detached=True), _free_port())
    assert result.returncode == 1
    assert "not the launched app" in result.stderr
    assert "PASS:" not in result.stdout


def test_missing_bundle_fails(tmp_path: Path) -> None:
    result = _run(tmp_path / "absent.app", _free_port())
    assert result.returncode == 1
    assert "not an app bundle" in result.stderr


def _scratch(tmp_path: Path) -> Path:
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    return scratch


@pytest.mark.skipif(sys.platform != "darwin", reason="smoke_app.sh targets macOS")
def test_work_folder_is_removed_after_a_pass(tmp_path: Path) -> None:
    scratch = _scratch(tmp_path)
    result = _run(_fake_app(tmp_path, detached=False), _free_port(), scratch)
    assert result.returncode == 0, result.stderr
    assert list(scratch.iterdir()) == []


@pytest.mark.skipif(sys.platform != "darwin", reason="smoke_app.sh targets macOS")
def test_work_folder_is_removed_after_a_failure_and_the_log_is_shown(tmp_path: Path) -> None:
    scratch = _scratch(tmp_path)
    result = _run(_fake_app(tmp_path, detached=True), _free_port(), scratch)
    assert result.returncode == 1
    assert list(scratch.iterdir()) == []


@pytest.mark.skipif(sys.platform != "darwin", reason="smoke_app.sh targets macOS")
def test_work_folder_is_kept_with_smoke_keep(tmp_path: Path) -> None:
    scratch = _scratch(tmp_path)
    result = _run(_fake_app(tmp_path, detached=False), _free_port(), scratch, keep=True)
    assert result.returncode == 0, result.stderr
    kept = list(scratch.iterdir())
    assert len(kept) == 1
    assert str(kept[0].resolve()) in result.stderr or kept[0].name in result.stderr
    assert (kept[0] / "OnCue.app").is_dir()


@pytest.mark.skipif(sys.platform != "darwin", reason="smoke_app.sh targets macOS")
def test_failed_copy_leaves_no_temp_folder(tmp_path: Path) -> None:
    app = _fake_app(tmp_path, detached=False)
    unreadable = app / "Contents" / "unreadable"
    unreadable.write_text("x", encoding="utf-8")
    unreadable.chmod(0o000)
    tmpdir = tmp_path / "scratch"
    tmpdir.mkdir()
    try:
        result = _run(app, _free_port(), tmpdir=tmpdir)
    finally:
        unreadable.chmod(0o644)
    if os.geteuid() == 0:
        pytest.skip("root can read a mode 000 file, the copy does not fail")
    assert result.returncode != 0
    assert list(tmpdir.glob("oncue-smoke.*")) == []


@pytest.mark.skipif(sys.platform != "darwin", reason="smoke_app.sh targets macOS")
def test_app_ignoring_sigterm_is_killed_and_the_work_folder_removed(tmp_path: Path) -> None:
    import time

    server = tmp_path / "server.py"
    server.write_text(SERVER, encoding="utf-8")
    app = tmp_path / "Stubborn.app"
    macos = app / "Contents" / "MacOS"
    macos.mkdir(parents=True)
    exe = macos / "fake"
    loop = f'while true; do "{sys.executable}" "{server}"; done\n'
    exe.write_text("#!/bin/bash\ntrap '' TERM\n" + loop, encoding="utf-8")
    exe.chmod(0o755)
    scratch = _scratch(tmp_path)
    env = {
        "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
        "SMOKE_REQUIRE_SHELL": "0",  # isolate the stage under test
        "SMOKE_PORT": str(_free_port()),
        "SMOKE_TIMEOUT": "15",
        "SMOKE_STOP_TIMEOUT": "2",
        "SMOKE_TRANSCRIBE": "0",
        "TMPDIR": str(scratch),
    }
    started = time.monotonic()
    result = subprocess.run(
        ["bash", str(SCRIPT), str(app), "15"], capture_output=True, text=True, env=env, timeout=60, check=False
    )
    assert time.monotonic() - started < 40
    assert "SIGKILL" in result.stderr
    assert result.returncode == 1, result.stderr
    assert "PASS: {" not in result.stdout
    assert list(scratch.glob("oncue-smoke.*")) == []


def _app_with_python(tmp_path: Path) -> Path:
    """A fake app whose bundle interpreter is the test interpreter (reads the code from -c)."""
    app = _fake_app(tmp_path, detached=False)
    py = app / "Contents" / "MacOS" / "python"
    py.write_text(f'#!/bin/bash\nexec "{sys.executable}" "$@"\n', encoding="utf-8")
    py.chmod(0o755)
    return app


def _run_with_modules(app: Path, modules: str) -> subprocess.CompletedProcess[str]:
    env = {
        "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
        "SMOKE_REQUIRE_SHELL": "0",  # isolate the stage under test
        "SMOKE_PORT": str(_free_port()),
        "SMOKE_TIMEOUT": "15",
        "SMOKE_TRANSCRIBE": "0",
        "SMOKE_IMPORT_MODULES": modules,
    }
    return subprocess.run(
        ["bash", str(SCRIPT), str(app), "15"], capture_output=True, text=True, env=env, timeout=60, check=False
    )


@pytest.mark.skipif(sys.platform != "darwin", reason="smoke_app.sh targets macOS")
def test_import_check_passes_when_the_bundle_python_imports_the_modules(tmp_path: Path) -> None:
    result = _run_with_modules(_app_with_python(tmp_path), "json ssl")
    assert result.returncode == 0, result.stderr
    assert "imports ok: json ssl" in result.stdout


@pytest.mark.skipif(sys.platform != "darwin", reason="smoke_app.sh targets macOS")
def test_import_check_fails_with_the_module_name(tmp_path: Path) -> None:
    result = _run_with_modules(_app_with_python(tmp_path), "json no_such_module_xyz")
    assert result.returncode == 1
    assert "cannot import no_such_module_xyz" in result.stderr
    assert "PASS:" not in result.stdout


@pytest.mark.skipif(sys.platform != "darwin", reason="smoke_app.sh targets macOS")
def test_missing_bundle_python_is_skipped_unless_required(tmp_path: Path) -> None:
    app = _fake_app(tmp_path, detached=False)
    assert "no bundle interpreter (skipped)" in _run(app, _free_port()).stdout
    env = {
        "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
        "SMOKE_REQUIRE_SHELL": "0",  # isolate the stage under test
        "SMOKE_PORT": str(_free_port()),
        "SMOKE_REQUIRE_BAR": "1",
        "SMOKE_TRANSCRIBE": "0",
    }
    strict = subprocess.run(
        ["bash", str(SCRIPT), str(app), "15"], capture_output=True, text=True, env=env, timeout=60, check=False
    )
    assert strict.returncode == 1 and "has no interpreter" in strict.stderr


@pytest.mark.skipif(sys.platform != "darwin", reason="smoke_app.sh targets macOS")
def test_import_check_reads_only_the_bundle_library(tmp_path: Path) -> None:
    app = _app_with_python(tmp_path)
    lib = app / "Contents" / "Resources" / "lib" / "python3.12"
    lib.mkdir(parents=True)
    (lib / "only_in_bundle_xyz.py").write_text("VALUE = 1\n", encoding="utf-8")
    assert _run_with_modules(app, "only_in_bundle_xyz").returncode == 0
    (lib / "only_in_bundle_xyz.py").unlink()
    assert _run_with_modules(app, "only_in_bundle_xyz").returncode == 1


@pytest.mark.skipif(sys.platform != "darwin", reason="smoke_app.sh targets macOS")
def test_import_check_does_not_read_the_working_directory(tmp_path: Path) -> None:
    # python -c prepends the current directory to sys.path; the import check must import only from
    # the bundle, so a module sitting in the directory the script was started in must not satisfy it.
    app = _app_with_python(tmp_path)
    workdir = tmp_path / "cwd"
    workdir.mkdir()
    (workdir / "only_in_cwd_xyz.py").write_text("VALUE = 1\n", encoding="utf-8")
    env = {
        "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
        "SMOKE_REQUIRE_SHELL": "0",  # isolate the stage under test
        "SMOKE_PORT": str(_free_port()),
        "SMOKE_TIMEOUT": "15",
        "SMOKE_TRANSCRIBE": "0",
        "SMOKE_IMPORT_MODULES": "only_in_cwd_xyz",
    }
    result = subprocess.run(
        ["bash", str(SCRIPT), str(app), "15"],
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
        check=False,
        cwd=workdir,
    )
    assert result.returncode == 1
    assert "cannot import only_in_cwd_xyz" in result.stderr


def test_default_import_modules_include_the_google_namespace_and_not_protobuf() -> None:
    text = SCRIPT.read_text(encoding="utf-8")
    assert "google.genai" in text
    assert "google._upb" not in text  # no pinned package of the app asks for protobuf


# ---- the transcription stage ------------------------------------------------------------------
# The fake app serves /status and the start page like the real one, then plays the part of
# scripts/record_server.py: it finds the session the smoke planted in its HOME and writes the file
# the transcription worker would write.

TRANSCRIBE_SERVER = """\
import os, signal, sys, threading, time
from pathlib import Path
# Before the imports and the bind: app.log then shows how far a failed start got.
print(f"fake transcribe server starting at {time.time():.3f}", file=sys.stderr, flush=True)
import http.server, socketserver

MODE = __MODE_LITERAL__


def sessions_dir():
    return Path(os.environ["HOME"]) / "Library" / "Application Support" / "OnCue" / "data" / "sessions"


def planted_session():
    base = sessions_dir()
    if not base.is_dir():
        return None
    for entry in sorted(p for p in base.iterdir() if p.is_dir()):
        if (entry / ".transcribe-pending").exists():
            return entry
    return None


def write_outcome():
    session = planted_session()
    print(f"fake transcribe server found session {session}", file=sys.stderr, flush=True)
    if session is None:
        return
    if MODE == "words":
        (session / "transcript.md").write_text(
            "# Transcript\\n\\nDate: 2026-01-01\\nStart time: 10:00\\nDuration: 00:02\\n\\n"
            "[00:00] Other: hello there from the prospect\\n"
            "[00:01] Me: this is a test\\n",
            encoding="utf-8",
        )
    elif MODE == "empty":
        (session / "transcript.md").write_text("# Transcript\\n\\n(No speech detected.)\\n", encoding="utf-8")
    elif MODE == "failed":
        (session / "transcription-failed.txt").write_text("whisper-cli exited 139\\n", encoding="utf-8")
    elif MODE == "sigkill":
        pass
    # "none": the app stays up and writes nothing.


class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/status":
            body = ('{"phase": "idle", "pid": %d, "coach": null, "silence_prompt": null}' % os.getpid()).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            body = b"<html>recorder</html>"
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            write_outcome()
            if MODE == "sigkill":
                # After /status and the start page: the smoke is in (or about to enter) the
                # transcription wait when the app dies, as the Hardened Runtime crash does.
                threading.Timer(1.0, lambda: os.kill(os.getpid(), signal.SIGKILL)).start()
    def log_message(self, *a):
        pass


class Server(http.server.HTTPServer):
    def server_bind(self):
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]


srv = Server(("127.0.0.1", int(os.environ["WS_HUB_PORT"])), H)
print(f"fake transcribe server listening on 127.0.0.1:{os.environ['WS_HUB_PORT']}", file=sys.stderr, flush=True)
threading.Timer(25, srv.shutdown).start()
srv.serve_forever()
"""


def _transcribe_app(tmp_path: Path, mode: str) -> Path:
    return _fake_app(tmp_path, detached=False, server_source=TRANSCRIBE_SERVER.replace("__MODE_LITERAL__", repr(mode)))


def _tiny_model(tmp_path: Path) -> Path:
    model = tmp_path / "ggml-large-v3-turbo.bin"
    model.write_bytes(b"tiny model placeholder for the smoke's existence check")
    return model


@pytest.mark.skipif(sys.platform != "darwin", reason="smoke_app.sh targets macOS")
def test_transcription_writes_words_and_the_smoke_passes(tmp_path: Path) -> None:
    result = _run(
        _transcribe_app(tmp_path, "words"),
        _free_port(),
        transcribe="1",
        model=_tiny_model(tmp_path),
        transcribe_timeout="20",
    )
    assert result.returncode == 0, result.stderr
    assert "transcription wrote" in result.stderr
    assert "app copy ran outside the repo" in result.stdout


@pytest.mark.skipif(sys.platform != "darwin", reason="smoke_app.sh targets macOS")
def test_app_killed_during_transcription_fails_with_the_signal(tmp_path: Path) -> None:
    result = _run(
        _transcribe_app(tmp_path, "sigkill"),
        _free_port(),
        transcribe="1",
        model=_tiny_model(tmp_path),
        transcribe_timeout="20",
    )
    assert result.returncode == 1
    assert "killed by signal 9" in result.stderr
    assert "DiagnosticReports" in result.stderr
    assert "PASS:" not in result.stdout


@pytest.mark.skipif(sys.platform != "darwin", reason="smoke_app.sh targets macOS")
def test_transcription_failed_note_fails_and_prints_its_text(tmp_path: Path) -> None:
    result = _run(
        _transcribe_app(tmp_path, "failed"),
        _free_port(),
        transcribe="1",
        model=_tiny_model(tmp_path),
        transcribe_timeout="20",
    )
    assert result.returncode == 1
    assert "transcription-failed.txt" in result.stderr
    assert "whisper-cli exited 139" in result.stderr


@pytest.mark.skipif(sys.platform != "darwin", reason="smoke_app.sh targets macOS")
def test_transcript_without_words_fails(tmp_path: Path) -> None:
    result = _run(
        _transcribe_app(tmp_path, "empty"),
        _free_port(),
        transcribe="1",
        model=_tiny_model(tmp_path),
        transcribe_timeout="20",
    )
    assert result.returncode == 1
    assert "0 words with letters" in result.stderr


@pytest.mark.skipif(sys.platform != "darwin", reason="smoke_app.sh targets macOS")
def test_no_transcript_within_the_timeout_fails(tmp_path: Path) -> None:
    result = _run(
        _transcribe_app(tmp_path, "none"),
        _free_port(),
        transcribe="1",
        model=_tiny_model(tmp_path),
        transcribe_timeout="2",
    )
    assert result.returncode == 1
    assert "no transcript.md" in result.stderr
    assert "within 2s" in result.stderr


@pytest.mark.skipif(sys.platform != "darwin", reason="smoke_app.sh targets macOS")
def test_missing_model_fails_naming_smoke_model_before_starting_the_app(tmp_path: Path) -> None:
    result = _run(
        _fake_app(tmp_path, detached=False),
        _free_port(),
        transcribe="1",
        model=tmp_path / "absent-model.bin",
    )
    assert result.returncode == 1
    assert "SMOKE_MODEL=" in result.stderr and "does not exist" in result.stderr
    assert "Starting" not in result.stdout


@pytest.mark.skipif(sys.platform != "darwin", reason="smoke_app.sh targets macOS")
def test_planted_session_metadata_has_the_recorder_fields(tmp_path: Path) -> None:
    scratch = _scratch(tmp_path)
    result = _run(
        _transcribe_app(tmp_path, "words"),
        _free_port(),
        scratch,
        keep=True,
        transcribe="1",
        model=_tiny_model(tmp_path),
        transcribe_timeout="20",
    )
    assert result.returncode == 0, result.stderr
    kept = list(scratch.iterdir())
    assert len(kept) == 1
    sessions = kept[0] / "home" / "Library" / "Application Support" / "OnCue" / "data" / "sessions"
    session_dirs = [entry for entry in sessions.iterdir() if entry.is_dir()]
    assert len(session_dirs) == 1
    session = session_dirs[0]
    assert stat.S_IMODE(session.stat().st_mode) == 0o700
    assert (session / ".transcribe-pending").is_file()
    metadata = json.loads((session / "metadata.json").read_text(encoding="utf-8"))
    for key in (
        "session_id",
        "started_at",
        "ended_at",
        "duration_ms",
        "duration_ms_per_stream",
        "end_padding_ms",
        "sample_rate",
        "channels",
        "stream_labels",
    ):
        assert key in metadata, key
    assert metadata["session_id"] == session.name
    assert (metadata["sample_rate"], metadata["channels"]) == (16000, 1)
    assert metadata["stream_labels"] == ["prospect", "self"]
    assert set(metadata["duration_ms_per_stream"]) == {"prospect", "self"}
    assert set(metadata["end_padding_ms"]) == {"prospect", "self"}
    assert metadata["duration_ms"] > 0
    assert metadata["duration_ms"] == max(metadata["duration_ms_per_stream"].values())
    assert (session / "prospect.wav").is_file() and (session / "self.wav").is_file()


def test_smoke_links_the_model_file_name_the_app_asks_for(monkeypatch) -> None:
    from oncue.core.model_download import model_spec

    monkeypatch.setattr(sys, "platform", "darwin")
    assert f'MODEL_FILE_NAME="{model_spec().filename}"' in SCRIPT.read_text(encoding="utf-8")


def test_build_dmg_smokes_the_signed_app_after_signing_and_before_the_dmg() -> None:
    text = (ROOT / "scripts" / "build_dmg.sh").read_text(encoding="utf-8")
    verify = text.index("codesign --verify --strict")
    smoke = text.index('bash "$REPO_ROOT/scripts/smoke_app.sh"')
    dmg = text.index("hdiutil create")
    assert verify < smoke < dmg
    assert "SMOKE_REQUIRE_SHELL=1" in text
    assert "ONCUE_SKIP_SMOKE" in text
    assert "ONCUE_SKIP_SMOKE=1" in text and "WARNING" in text


@pytest.mark.skipif(sys.platform != "darwin", reason="real shell executable")
@pytest.mark.parametrize("bad", [None, "runtime", "version", "binary"])
def test_shell_preflight_without_starting_an_app(pieces, built_shell, bad):
    from tests.test_shell_app import assemble

    app, main, _shell = pieces
    result = assemble(app, built_shell)
    assert result.returncode == 0, result.stderr
    if bad == "runtime":
        main.with_name("OnCue-runtime").rename(main.with_name("absent"))
    elif bad == "version":
        (app / "Contents/Info.plist").write_bytes(b"invalid plist")
    elif bad == "binary":
        main.chmod(0o644)
    # Execute the production preflight alone; never open a window or start the runtime.
    code = SCRIPT.read_text().split("check_shell_bundle() {", 1)[1].split("check_shell_runtime() {", 1)[0]
    result = subprocess.run(
        ["bash", "-c", "check_shell_bundle() {" + code + '\ncheck_shell_bundle "$1"', "check", str(app)],
        capture_output=True,
        text=True,
    )
    assert (result.returncode == 0) is (bad is None), result.stderr


@pytest.mark.parametrize("identity", [{}, {"app": None}, {"app": []}, {"app": "unknown"}, {"app": "oncue"}])
def test_shell_runtime_evidence_requires_identity_and_direct_child(tmp_path, identity):
    status = tmp_path / "status.json"
    status.write_text(json.dumps(identity))
    code = SCRIPT.read_text().split("check_shell_runtime() {", 1)[1].split('if [[ "$SHELL_REQUIRED"', 1)[0]
    result = subprocess.run(
        [
            "bash",
            "-c",
            "check_shell_runtime() {" + code + '\ncheck_shell_runtime "$1" "$$" "$2"',
            "check",
            str(status),
            str(tmp_path),
        ],
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    assert ("not a shell child" if identity.get("app") == "oncue" else "identity is not oncue") in result.stderr


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS process executable paths")
def test_shell_runtime_accepts_the_owned_child_without_starting_a_server(tmp_path):
    runtime = tmp_path / "Contents/MacOS/OnCue-runtime"
    runtime.parent.mkdir(parents=True)
    # Built here, not copied from /bin/sleep: that one is arm64e, and macOS 15 kills a re-signed arm64e copy.
    source = "#include <unistd.h>\nint main(void) { sleep(30); return 0; }\n"
    subprocess.run(["cc", "-x", "c", "-o", str(runtime), "-"], input=source, text=True, check=True)
    status = tmp_path / "status.json"
    status.write_text('{"app": "oncue"}')
    code = SCRIPT.read_text().split("check_shell_runtime() {", 1)[1].split('if [[ "$SHELL_REQUIRED"', 1)[0]
    child = subprocess.Popen([str(runtime)])
    try:
        result = subprocess.run(
            [
                "bash",
                "-c",
                "check_shell_runtime() {" + code + '\ncheck_shell_runtime "$1" "$2" "$3"',
                "check",
                str(status),
                str(os.getpid()),
                str(tmp_path),
            ],
            capture_output=True,
            text=True,
        )
        assert child.poll() is None, f"the child stopped by itself: {child.returncode}"
        assert result.returncode == 0, result.stderr
    finally:
        child.terminate()
        child.wait(timeout=5)


@pytest.mark.parametrize(
    ("child", "parent_ok", "accepted"),
    [
        ("alias/Contents/MacOS/OnCue-runtime", True, True),
        ("real/Contents/MacOS/OnCue-runtime", True, True),
        ("alias/Contents/MacOS/Other-runtime", True, False),
        ("elsewhere/Contents/MacOS/OnCue-runtime", True, False),
        ("alias/Contents/MacOS/OnCue-runtime", False, False),
    ],
)
def test_shell_runtime_matches_the_child_by_resolved_path(tmp_path, child, parent_ok, accepted):
    """The kernel may spell the path through a symlink (/var vs /private/var); the executable must still match."""
    for name in ("real", "elsewhere"):
        (tmp_path / name / "Contents/MacOS").mkdir(parents=True)
        for exe in ("OnCue-runtime", "Other-runtime"):
            (tmp_path / name / "Contents/MacOS" / exe).write_text("")
    (tmp_path / "alias").symlink_to(tmp_path / "real")
    status = tmp_path / "status.json"
    status.write_text('{"app": "oncue"}')
    code = SCRIPT.read_text().split("check_shell_runtime() {", 1)[1].split('if [[ "$SHELL_REQUIRED"', 1)[0]
    fake_ps = f'ps() {{ echo "  {"4242" if parent_ok else "1"} {tmp_path / child}"; }}\n'
    result = subprocess.run(
        [
            "bash",
            "-c",
            fake_ps + "check_shell_runtime() {" + code + '\ncheck_shell_runtime "$1" 4242 "$2"',
            "check",
            str(status),
            str(tmp_path / "real"),
        ],
        capture_output=True,
        text=True,
    )
    assert (result.returncode == 0) is accepted, result.stderr
    if not accepted:
        assert "not a shell child" in result.stderr


def test_shell_runtime_match_survives_a_long_ps_listing_under_pipefail(tmp_path):
    """The match comes first and thousands of lines follow: the matcher must drain ps, or SIGPIPE fails the pipeline."""
    (tmp_path / "real/Contents/MacOS").mkdir(parents=True)
    (tmp_path / "real/Contents/MacOS/OnCue-runtime").write_text("")
    status = tmp_path / "status.json"
    status.write_text('{"app": "oncue"}')
    code = SCRIPT.read_text().split("check_shell_runtime() {", 1)[1].split('if [[ "$SHELL_REQUIRED"', 1)[0]
    fake_ps = (
        "ps() {\n"
        f'  echo "  4242 {tmp_path}/real/Contents/MacOS/OnCue-runtime"\n'
        "  for i in $(seq 1 20000); do echo \"  $i /usr/sbin/some-long-running-daemon-$i\" || return 1; done\n"
        "}\n"
    )
    result = subprocess.run(
        [
            "bash",
            "-c",
            "set -o pipefail\n"
            + fake_ps
            + "check_shell_runtime() {"
            + code
            + '\ncheck_shell_runtime "$1" 4242 "$2"',
            "check",
            str(status),
            str(tmp_path / "real"),
        ],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr


def test_shell_preflight_is_required_by_default_before_any_app_starts(tmp_path):
    app = tmp_path / "Old.app"
    (app / "Contents/MacOS").mkdir(parents=True)
    result = subprocess.run(
        ["bash", str(SCRIPT), str(app)],
        capture_output=True,
        text=True,
        env={"PATH": "/usr/bin:/bin", "SMOKE_TRANSCRIBE": "0"},
        timeout=10,
    )
    assert result.returncode == 1 and "no OnCue-runtime" in result.stderr
    assert "Starting" not in result.stdout
    source = SCRIPT.read_text()
    assert "Contents/Helpers/OnCue Bar.app" not in source and "bar_pids" not in source


def _shell_app_with_slow_version(tmp_path: Path, sleep_seconds: str) -> Path:
    """A fake bundle whose OnCue answers --shell-version only after sleep_seconds."""
    app = tmp_path / "Slow.app"
    macos = app / "Contents" / "MacOS"
    macos.mkdir(parents=True)
    (app / "Contents/Info.plist").write_bytes(plistlib.dumps({"CFBundleShortVersionString": "1.2.3"}))
    for name, body in (("OnCue", f"sleep {sleep_seconds}\necho 1.2.3\n"), ("OnCue-runtime", "exit 0\n")):
        exe = macos / name
        exe.write_text("#!/bin/bash\n" + body, encoding="utf-8")
        exe.chmod(0o755)
    return app


@pytest.mark.skipif(sys.platform != "darwin", reason="smoke_app.sh targets macOS")
def test_shell_version_timeout_fails_with_one_line_and_no_traceback(tmp_path: Path) -> None:
    result = subprocess.run(
        ["bash", str(SCRIPT), str(_shell_app_with_slow_version(tmp_path, "2"))],
        capture_output=True,
        text=True,
        env={"PATH": "/usr/bin:/bin", "SMOKE_TRANSCRIBE": "0", "SMOKE_SHELL_VERSION_TIMEOUT": "1"},
        timeout=30,
        check=False,
    )
    assert result.returncode != 0
    assert result.stderr.strip() == "FAIL: OnCue --shell-version did not answer within 1 s"
    assert "Starting" not in result.stdout


@pytest.mark.skipif(sys.platform != "darwin", reason="smoke_app.sh targets macOS")
def test_shell_version_within_the_timeout_passes_and_reports_the_duration(tmp_path: Path) -> None:
    app = _shell_app_with_slow_version(tmp_path, "0.2")
    code = SCRIPT.read_text().split("check_shell_bundle() {", 1)[1].split("check_shell_runtime() {", 1)[0]
    result = subprocess.run(
        ["bash", "-c", "check_shell_bundle() {" + code + '\ncheck_shell_bundle "$1"', "check", str(app)],
        capture_output=True,
        text=True,
        env={"PATH": "/usr/bin:/bin", "SMOKE_SHELL_VERSION_TIMEOUT": "10"},
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    match = re.fullmatch(r"shell-version: 1\.2\.3 in (\d+\.\d\d) s\n", result.stdout)
    assert match is not None, result.stdout
    assert float(match.group(1)) >= 0.2
