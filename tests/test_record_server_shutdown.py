"""Shutdown transition and start-up recovery of the one server's notetaker."""

# ruff: noqa: F811  (fixtures come from tests.one_server and are used as arguments)
from __future__ import annotations

import json
import os
import time
import wave
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from oncue.notetaker import i18n as nt_i18n
from oncue.notetaker import recovery
from tests.one_server import BASE, WS_GOOD, FakeEngine, _write_wav, jobs, recv_until
from tests.one_server import rs as one_server  # noqa: F401  (a fixture)

MARKER = ".transcribe-pending"
OWNED = ".recording"


@pytest.fixture
def rs(one_server, monkeypatch):
    monkeypatch.setattr(one_server.runtime.transcription, "ensure_worker", lambda: None)
    monkeypatch.setattr(nt_i18n, "language", lambda: "en")
    return one_server


def _client(rs) -> TestClient:
    return TestClient(rs.app, base_url=BASE, client=("127.0.0.1", 50000))


def _queued(rs) -> list[str]:
    return [jobs(rs).get_nowait()[0].name for _ in range(jobs(rs).qsize())]


def _session(rs, name: str, *, age_s: float = 600.0, wavs: tuple[str, ...] = ("self.wav",), owned: bool = True) -> Path:
    folder = Path(rs.OUT_DIR) / name
    folder.mkdir()
    if owned:
        (folder / OWNED).touch()
    for wav in wavs:
        _write_wav(folder / wav)
        os.utime(folder / wav, (time.time() - age_s,) * 2)
    return folder


def test_shutdown_finishes_a_running_recording_once_and_marks_it(rs, monkeypatch) -> None:
    stops = []
    original = FakeEngine.stop
    monkeypatch.setattr(FakeEngine, "stop", lambda self: stops.append(1) or original(self))
    with _client(rs) as client, client.websocket_connect("/ws", headers=WS_GOOD) as ws:
        ws.receive_json()
        ws.send_json({"action": "start", "mic": None})
        recv_until(ws, lambda m: m["type"] == "state" and m["phase"] == "recording")
    assert stops == [1]
    assert (FakeEngine.session_dir / "metadata.json").exists()
    assert (FakeEngine.session_dir / MARKER).exists()
    assert not (FakeEngine.session_dir / OWNED).exists()
    assert jobs(rs).empty()


def test_marker_exists_while_recording_and_is_gone_after_a_normal_stop(rs) -> None:
    with _client(rs) as client, client.websocket_connect("/ws", headers=WS_GOOD) as ws:
        ws.receive_json()
        ws.send_json({"action": "start", "mic": None})
        recv_until(ws, lambda m: m["type"] == "state" and m["phase"] == "recording")
        assert (FakeEngine.session_dir / OWNED).exists()
        ws.send_json({"action": "stop"})
        recv_until(ws, lambda m: m["type"] == "stopped")
        assert not (FakeEngine.session_dir / OWNED).exists()
        assert (FakeEngine.session_dir / MARKER).exists()


def test_failed_stop_keeps_the_marker_for_recovery(rs, monkeypatch) -> None:
    def boom(self):
        raise RuntimeError("device gone")

    monkeypatch.setattr(FakeEngine, "stop", boom)
    with _client(rs) as client, client.websocket_connect("/ws", headers=WS_GOOD) as ws:
        ws.receive_json()
        ws.send_json({"action": "start", "mic": None})
        recv_until(ws, lambda m: m["type"] == "state" and m["phase"] == "recording")
        ws.send_json({"action": "stop"})
        recv_until(ws, lambda m: m["type"] == "state" and m["phase"] != "recording")
    assert (FakeEngine.session_dir / OWNED).exists()


def test_websocket_actions_are_refused_while_closing(rs) -> None:
    rs.state.closing = True
    with _client(rs) as client, client.websocket_connect("/ws", headers=WS_GOOD) as ws:
        ws.receive_json()
        for action in ("start", "stop", "bogus"):
            ws.send_json({"action": action})
            assert ws.receive_json() == {"type": "error", "reason": "OnCue is shutting down"}
    assert rs.state.recording.engine is None
    assert not FakeEngine.session_dir.exists()


def test_pending_session_goes_back_in_the_queue(rs) -> None:
    folder = _session(rs, "20261101-100000")
    (folder / MARKER).touch()
    with _client(rs):
        assert _queued(rs) == [folder.name]


def test_pending_session_with_a_transcript_is_not_queued_again(rs) -> None:
    folder = _session(rs, "20261101-100000")
    (folder / MARKER).touch()
    (folder / "transcript.md").write_text("done", encoding="utf-8")
    recovery.recover_sessions(rs.sessions, rs.runtime.transcription.enqueue, None)
    assert _queued(rs) == []


def test_folder_without_the_marker_is_never_touched(rs) -> None:
    folder = _session(rs, "20261101-100000", wavs=("self.wav", "prospect.wav"), owned=False)

    def snapshot() -> dict[str, tuple[bytes, int]]:
        return {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in folder.iterdir()}

    before = snapshot()
    recovery.recover_sessions(rs.sessions, rs.runtime.transcription.enqueue, None)
    assert snapshot() == before
    assert _queued(rs) == []


def test_folder_with_a_recovery_note_is_left_alone(rs) -> None:
    folder = _session(rs, "20261101-100000")
    (folder / "recovery-failed.txt").write_text("ValueError: eerder\n", encoding="utf-8")
    recovery.recover_sessions(rs.sessions, rs.runtime.transcription.enqueue, None)
    assert (folder / "recovery-failed.txt").read_text(encoding="utf-8") == "ValueError: eerder\n"
    assert not (folder / "metadata.json").exists()
    assert (folder / OWNED).exists()
    assert _queued(rs) == []


def test_old_session_without_metadata_is_recovered_and_queued(rs) -> None:
    folder = _session(rs, "20261101-100000", wavs=("self.wav", "prospect.wav"))
    recovery.recover_sessions(rs.sessions, rs.runtime.transcription.enqueue, None)
    meta = json.loads((folder / "metadata.json").read_text(encoding="utf-8"))
    assert (meta["recovered"], meta["session_id"], meta["duration_ms"]) == (True, folder.name, 100)
    assert meta["duration_ms_per_stream"] == {"prospect": 100, "self": 100}
    assert meta["end_padding_ms"] == {"prospect": 0, "self": 0}
    assert (meta["sample_rate"], meta["channels"]) == (16000, 1)
    assert (folder / MARKER).exists()
    assert not (folder / OWNED).exists()
    assert _queued(rs) == [folder.name]


def test_wav_header_is_fixed_without_touching_the_audio(rs) -> None:
    folder = _session(rs, "20261101-100000")
    wav = folder / "self.wav"
    raw = bytearray(wav.read_bytes())
    raw[44:] = bytes(range(256)) * 25
    raw[40:44] = (200).to_bytes(4, "little")  # header claims 100 frames, 3200 are on disk
    wav.write_bytes(bytes(raw))
    os.utime(wav, (time.time() - 600,) * 2)
    data_before = bytes(raw[44:])
    recovery.recover_sessions(rs.sessions, rs.runtime.transcription.enqueue, None)
    with wave.open(str(wav), "rb") as wf:
        assert wf.getnframes() == 3200
    assert wav.read_bytes()[44:] == data_before
    assert json.loads((folder / "metadata.json").read_text(encoding="utf-8"))["duration_ms"] == 200


def test_young_session_is_skipped(rs) -> None:
    folder = _session(rs, "20261101-100000", age_s=5)
    recovery.recover_sessions(rs.sessions, rs.runtime.transcription.enqueue, None)
    assert not (folder / "metadata.json").exists()
    assert _queued(rs) == []


def test_unreadable_wav_gets_a_reason_and_is_not_queued(rs) -> None:
    folder = _session(rs, "20261101-100000")
    (folder / "self.wav").write_bytes(b"not a wav file at all")
    os.utime(folder / "self.wav", (time.time() - 600,) * 2)
    recovery.recover_sessions(rs.sessions, rs.runtime.transcription.enqueue, None)
    assert "geen WAV-bestand" in (folder / "recovery-failed.txt").read_text(encoding="utf-8")
    assert not (folder / "metadata.json").exists()
    assert (folder / "self.wav").read_bytes() == b"not a wav file at all"
    assert _queued(rs) == []


@pytest.mark.parametrize("done", ["transcript.md", "transcription-failed.txt"])
def test_finished_sessions_are_left_alone(rs, done) -> None:
    folder = _session(rs, "20261101-100000")
    (folder / done).write_text("{}", encoding="utf-8")
    before = sorted(p.name for p in folder.iterdir())
    recovery.recover_sessions(rs.sessions, rs.runtime.transcription.enqueue, None)
    assert sorted(p.name for p in folder.iterdir()) == before
    assert _queued(rs) == []


def test_a_crash_between_metadata_and_the_pending_marker_recovers(rs) -> None:
    folder = _session(rs, "20261101-100000-k3m7qz", age_s=1.0)  # age does not matter once metadata is there
    (folder / "metadata.json").write_text("{}", encoding="utf-8")
    recovery.recover_sessions(rs.sessions, rs.runtime.transcription.enqueue, None)
    assert _queued(rs) == ["20261101-100000-k3m7qz"]
    assert (folder / ".transcribe-pending").exists() and not (folder / OWNED).exists()


def test_shutdown_right_after_a_stop_waits_for_that_stop_and_leaves_the_marker(rs, tmp_path) -> None:
    import asyncio

    from tests.test_server_shutdown import SpyEngine

    session = tmp_path / "sessions" / "20261124-100000-abcdef"
    session.mkdir()
    (session / OWNED).touch()
    rs.state.recording.engine = SpyEngine(session, [], None)

    async def run() -> None:
        stopping = asyncio.create_task(rs.runtime.controller.stop())
        await asyncio.sleep(0)  # the stop has taken the engine and runs as a task
        await rs.runtime.shutdown()
        assert stopping.done() and stopping.result().ok

    asyncio.run(run())
    assert (session / MARKER).exists() and not (session / OWNED).exists()
    assert (session / "metadata.json").exists()
