import asyncio
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from oncue.server.first_start_deps import tap_probe
from oncue.server.recording import RecordingController
from oncue.server.state import AppState
from oncue.wizard import detectors
from tests.test_first_start import JSON_HEADERS, client, rs  # noqa: F401

URL = "/api/permissions/system-audio/probe"
ROOT = Path(__file__).resolve().parents[1]
AUDIOTEE_STDERR = (ROOT / "tests" / "fixtures" / "audiotee_stderr.txt").read_bytes()
PLAIN_LINE = next(line for line in AUDIOTEE_STDERR.splitlines(keepends=True) if not line.startswith(b"{"))


@pytest.fixture
def child(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    popen = subprocess.Popen
    started = threading.Event()

    def use(pcm=b"\x01\x00", stderr=b"", delay=0):
        def spawn(args, **kwargs):
            code = f"import os,time;os.write(2,{stderr!r});time.sleep({delay});os.write(1,{pcm!r})"
            proc = popen([sys.executable, "-c", code] if delay != -1 else ["/absent/probe"], **kwargs)
            started.set()
            return proc

        monkeypatch.setattr(detectors.subprocess, "Popen", spawn)
        return started

    return use


@pytest.mark.parametrize(
    "pcm,stderr,delay,expected",
    [
        (b"\x01\x00", b"", 0, "granted"),
        (b"\0\0", b"", 0, "unknown"),
        (b"", b"", 0, "unknown"),
        (b"\1", b"", 0, "unknown"),
        (b"", b"", 3, "unknown"),
        (b"", b"", -1, "unknown"),
        # Granted: only a permission word or a JSON "error" message takes away the proof of a non-zero sample.
        (b"\1\0", b"garbled", 0, "granted"),
        (b"\1\0", b"\xff", 0, "granted"),
        (b"\1\0", b"{}", 0, "granted"),
        (b"\1\0", b'{"message_type":"error","data":{"message":"tap failed"}}', 0, "unknown"),
        pytest.param(b"\1\0", AUDIOTEE_STDERR, 0, "granted", id="audiotee-stderr-sound"),
        pytest.param(b"\0\0", AUDIOTEE_STDERR, 0, "unknown", id="audiotee-stderr-silence"),
        (b"\1\0", b'{"message_type":"stream_start"}', 0, "granted"),
        (b"", b"permission denied", 0, "denied"),
        (b"", b"not authorized", 0, "denied"),
    ],
)
def test_probe(child, tmp_path, monkeypatch, pcm, stderr, delay, expected):
    monkeypatch.chdir(tmp_path)
    started = child(pcm, stderr, delay)
    with ThreadPoolExecutor() as pool:
        first = pool.submit(detectors.probe_system_audio)
        if delay == 3:
            assert started.wait(1)
            assert detectors.probe_system_audio()["status"] == "busy"
        assert first.result()["status"] == expected
    assert tap_probe()["status"] == {"granted": "ok", "denied": "failed"}.get(expected, "unknown")
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(
    "order,expected",
    [("line_first", "granted"), ("sample_first", "granted"), ("no_line", "granted"), ("silence", "unknown")],
)
def test_probe_does_not_depend_on_when_the_plain_line_arrives(tmp_path, monkeypatch, order, expected):
    monkeypatch.setattr(sys, "platform", "darwin")
    written = tmp_path / "written"
    line = f"os.write(2,{PLAIN_LINE!r})"
    sample = "os.write(1,b'\\x01\\x00')"
    steps = {
        "line_first": [line, sample],
        "sample_first": [sample, line],
        "no_line": [sample],
        "silence": ["os.write(1,b'\\x00\\x00')", line],
    }[order]
    code = ";".join(["import os,pathlib", *steps, f"pathlib.Path({str(written)!r}).touch()"])
    popen, seen = subprocess.Popen, []

    def spawn(args, **kwargs):
        proc = popen([sys.executable, "-c", code], **kwargs)
        kill, communicate = proc.kill, proc.communicate

        def kill_after_child_wrote():
            deadline = time.monotonic() + 10
            while not written.exists() and time.monotonic() < deadline:
                time.sleep(0.01)
            kill()

        def record():
            out, err = communicate()
            seen.append(err)
            return out, err

        proc.kill, proc.communicate = kill_after_child_wrote, record
        return proc

    monkeypatch.setattr(detectors.subprocess, "Popen", spawn)
    assert detectors.probe_system_audio()["status"] == expected
    assert seen == [b"" if order == "no_line" else PLAIN_LINE]


def test_fixture_plain_line_matches_audiotee_start_line():
    source = ROOT / "vendor/audiotee/Sources/AudioTeeCore/Core/DeviceChangeLog.swift"
    start_line = source.read_text(encoding="utf-8").split("func startLine(", 1)[1].split("\n  }", 1)[0]
    prefix = PLAIN_LINE.decode().split(" ts=", 1)[0]
    assert prefix.split()[0] == "audiotee:"
    assert f'"{prefix} ts=' in start_line


@pytest.mark.parametrize("owner", ["voice", "engine", "starting", "stopping", "probing", "idle", "remote", "platform"])
def test_endpoint_admission(rs, client, child, monkeypatch, owner):  # noqa: F811
    module, _ = rs
    state = AppState()
    module.state = state
    module.app.state.runtime = module
    module._voice["recording"] = owner == "voice"
    if owner in {"engine", "starting", "stopping", "probing"}:
        setattr(state.recording, owner, True)
    started = child()
    headers = {**JSON_HEADERS, **({"origin": "http://remote.invalid"} if owner == "remote" else {})}
    if owner == "platform":
        monkeypatch.setattr(sys, "platform", "win32")
    response = client.post(URL, headers=headers)
    if owner == "remote":
        assert response.status_code == 403
    else:
        expected = "granted" if owner == "idle" else "busy" if owner == "probing" else "deferred"
        assert response.json()["status"] == ("not_applicable" if owner == "platform" else expected)
    assert started.is_set() == (owner == "idle")
    state.recording.probing = True
    controller = RecordingController(state, None, None)
    assert asyncio.run(controller.start(lambda _: pytest.fail("capture opened"))).status == "busy"
    module._voice["recording"], module._voice["probing"] = False, True
    assert client.post("/api/first-start/voice-test/record", headers=JSON_HEADERS).status_code == 409


OUTPUT_URL = "/api/permissions/system-audio/output"
SETTINGS = "output volume:{}, input volume:94, alert volume:100, output muted:{}"


@pytest.mark.parametrize(
    "settings,expected",
    [
        (SETTINGS.format(81, "false"), False),
        (SETTINGS.format(81, "true"), True),
        (SETTINGS.format(0, "false"), True),
        (SETTINGS.format("missing value", "missing value"), None),
        ("", None),
    ],
)
def test_parse_output_muted(settings, expected):
    assert detectors.parse_output_muted(settings + "\n") is expected


@pytest.mark.parametrize(
    "failure",
    [subprocess.TimeoutExpired("osascript", 2), subprocess.CalledProcessError(1, "osascript"), OSError("absent")],
)
def test_output_muted_is_unknown_when_the_read_fails(monkeypatch, failure):
    monkeypatch.setattr(sys, "platform", "darwin")
    seen = []

    def run(args, **kwargs):
        seen.append(kwargs["timeout"])
        raise failure

    monkeypatch.setattr(detectors.subprocess, "run", run)
    assert detectors.output_muted() is None
    assert seen == [2]


def test_output_muted_is_unknown_on_another_platform(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(detectors.subprocess, "run", lambda *a, **k: pytest.fail("must not run"))
    assert detectors.output_muted() is None


def test_output_route_is_guarded(rs, client, monkeypatch):  # noqa: F811
    monkeypatch.setattr(detectors, "output_muted", lambda: True)
    assert client.get(OUTPUT_URL, headers=JSON_HEADERS).json() == {"muted": True}
    remote = {**JSON_HEADERS, "origin": "http://remote.invalid"}
    assert client.get(OUTPUT_URL, headers=remote).status_code == 403
