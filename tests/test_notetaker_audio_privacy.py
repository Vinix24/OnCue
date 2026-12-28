"""Notetaker audio privacy: keep-audio opt-out, owner-only modes, library state."""

# ruff: noqa: F811  (fixtures come from tests.one_server and are used as arguments)
from __future__ import annotations

import json
import os
import stat
from datetime import datetime
from pathlib import Path

import numpy as np
import pytest

from oncue.audio.recorder import AudioRecorder
from oncue.notetaker import recovery
from oncue.notetaker import transcription as nt_transcription
from oncue.server import transcription as server_transcription
from tests.one_server import FakeBackend, _write_wav, client, jobs  # noqa: F401  (client is a fixture)
from tests.one_server import rs as one_server  # noqa: F401  (a fixture)

SESSION = "20261110-090000"


@pytest.fixture
def rs(one_server, monkeypatch):
    monkeypatch.setattr(one_server.runtime.transcription, "ensure_worker", lambda: None)
    return one_server


def _session(
    rs,
    *,
    name: str = SESSION,
    wavs: tuple[str, ...] = ("self.wav", "prospect.wav"),
    metadata: dict | None = None,
    markers: tuple[str, ...] = (),
) -> Path:
    folder = Path(rs.OUT_DIR) / name
    folder.mkdir()
    for wav in wavs:
        _write_wav(folder / wav)
    (folder / "metadata.json").write_text(json.dumps(metadata or {"duration_ms": 100}), encoding="utf-8")
    for marker in markers:
        (folder / marker).touch()
    return folder


class _CaptureAudit:
    def __init__(self) -> None:
        self.records: list[dict] = []

    def write(self, record: dict) -> None:
        self.records.append(record)


def _run_job(
    rs,
    monkeypatch,
    folder: Path,
    *,
    keep: bool,
    backend: FakeBackend | None = None,
    audit=None,
) -> _CaptureAudit:
    monkeypatch.setattr(server_transcription, "keep_audio", lambda: keep)
    monkeypatch.setattr(rs.runtime.transcription, "_publish", lambda _loop: None)
    monkeypatch.setattr(jobs(rs), "task_done", lambda: None)
    # Keep the test off the real .vnx-data/audit ledger.
    audit = audit if audit is not None else _CaptureAudit()
    monkeypatch.setattr(nt_transcription, "get_audit_writer", lambda: audit)
    backend = backend or FakeBackend({"self": [{"start": 1.0, "end": 2.0, "text": "Hallo."}]})
    monkeypatch.setattr(nt_transcription, "build_backend", lambda *_: backend)
    rs.runtime.transcription.run_job(folder, None)
    return audit


def _metadata(folder: Path) -> dict:
    return json.loads((folder / "metadata.json").read_text(encoding="utf-8"))


def test_default_keeps_both_wavs_after_transcription(rs, monkeypatch) -> None:
    folder = _session(rs)
    _run_job(rs, monkeypatch, folder, keep=True)

    assert (folder / "transcript.md").is_file()
    assert (folder / "self.wav").is_file()
    assert (folder / "prospect.wav").is_file()
    assert "audio_removed" not in _metadata(folder)


def test_opt_out_removes_wavs_only_after_a_written_transcript(rs, monkeypatch) -> None:
    folder = _session(rs, markers=(".transcribe-pending",))
    _run_job(rs, monkeypatch, folder, keep=False)

    assert (folder / "transcript.md").is_file()
    assert not (folder / "self.wav").exists()
    assert not (folder / "prospect.wav").exists()
    metadata = _metadata(folder)
    assert metadata["audio_removed"] is True
    removed_at = datetime.fromisoformat(metadata["audio_removed_at"])
    assert removed_at.tzinfo is not None


def test_failed_transcription_keeps_both_wavs(rs, monkeypatch) -> None:
    folder = _session(rs)
    _run_job(rs, monkeypatch, folder, keep=False, backend=FakeBackend(error=RuntimeError("boom")))

    assert (folder / "transcription-failed.txt").is_file()
    assert (folder / "self.wav").is_file()
    assert (folder / "prospect.wav").is_file()
    assert "audio_removed" not in _metadata(folder)


def test_opt_out_writes_one_audio_removed_audit_record(rs, monkeypatch) -> None:
    capture = _CaptureAudit()
    folder = _session(rs)

    _run_job(rs, monkeypatch, folder, keep=False, audit=capture)

    assert len(capture.records) == 1
    record = capture.records[0]
    assert record["event_type"] == "audio_removed"
    assert record["session_id"] == folder.name
    assert sorted(record["files"]) == ["prospect.wav", "self.wav"]
    assert "ts" in record


def test_partial_removal_audits_the_wav_that_is_gone(rs, monkeypatch) -> None:
    capture = _CaptureAudit()
    folder = _session(rs)
    (folder / "transcript.md").write_text("[00:01] Ik: hallo\n", encoding="utf-8")
    monkeypatch.setattr(nt_transcription, "get_audit_writer", lambda: capture)

    original_unlink = Path.unlink

    def _unlink(self: Path, *args, **kwargs):
        if self.name == "self.wav":
            raise OSError("device busy")
        return original_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", _unlink)

    assert nt_transcription.remove_notetaker_audio(folder) is False
    assert not (folder / "prospect.wav").exists()
    assert (folder / "self.wav").is_file()
    assert len(capture.records) == 1
    record = capture.records[0]
    assert record["event_type"] == "audio_removed"
    assert record["session_id"] == folder.name
    assert record["files"] == ["prospect.wav"]
    assert "audio_removed" not in _metadata(folder)


def test_failing_audit_write_does_not_keep_the_wavs(rs, monkeypatch, caplog) -> None:
    class _FailingAudit:
        def write(self, record: dict) -> None:
            raise RuntimeError("audit ledger unavailable")

    folder = _session(rs)

    with caplog.at_level("ERROR", logger=server_transcription.logger.name):
        _run_job(rs, monkeypatch, folder, keep=False, audit=_FailingAudit())

    assert not (folder / "self.wav").exists()
    assert not (folder / "prospect.wav").exists()
    assert _metadata(folder)["audio_removed"] is True
    assert "audio-removal audit write failed" in caplog.text


@pytest.mark.parametrize("marker", [".recording", ".transcribe-pending"])
def test_pending_or_recording_session_keeps_its_audio(rs, marker) -> None:
    folder = _session(rs, markers=(marker,))

    assert nt_transcription.remove_notetaker_audio(folder) is False
    assert (folder / "self.wav").is_file()
    assert (folder / "prospect.wav").is_file()
    assert "audio_removed" not in _metadata(folder)


def test_unreadable_metadata_keeps_the_audio(rs) -> None:
    folder = _session(rs)
    (folder / "transcript.md").write_text("[00:01] Ik: hallo\n", encoding="utf-8")
    (folder / "metadata.json").write_text("{not json", encoding="utf-8")

    assert nt_transcription.remove_notetaker_audio(folder) is False
    assert (folder / "self.wav").is_file()
    assert (folder / "prospect.wav").is_file()
    assert (folder / "metadata.json").read_text(encoding="utf-8") == "{not json"


def test_retranscription_says_there_is_no_audio(rs, monkeypatch) -> None:
    folder = _session(rs)
    _run_job(rs, monkeypatch, folder, keep=False)

    with pytest.raises(RuntimeError, match="Geen opname gevonden"):
        rs.transcribe_session_dir(folder)


def test_invalid_keep_audio_value_keeps_the_audio(rs, monkeypatch, caplog) -> None:
    monkeypatch.setenv("NOTETAKER_KEEP_AUDIO", "maybe")

    assert nt_transcription.keep_audio() is True
    assert "Invalid NOTETAKER_KEEP_AUDIO" in caplog.text


def test_recorder_writes_owner_only_wavs_and_folder(tmp_path) -> None:
    recorder = AudioRecorder("20261110-090000", tmp_path, flush_seconds=1.0)
    recorder.write_chunk("self", np.zeros(1600, dtype=np.float32), 0)
    recorder.finalize()

    assert stat.S_IMODE(recorder.directory.stat().st_mode) == 0o700
    assert stat.S_IMODE((recorder.directory / "self.wav").stat().st_mode) == 0o600
    assert stat.S_IMODE((recorder.directory / "metadata.json").stat().st_mode) == 0o600


def test_recovery_restores_owner_only_modes(rs) -> None:
    folder = _session(rs, wavs=("self.wav",), markers=(".recording",))
    (folder / "metadata.json").unlink()
    os.chmod(folder, 0o755)
    os.chmod(folder / "self.wav", 0o644)
    os.utime(folder / "self.wav", (0, 0))

    recovery.recover_sessions(rs.sessions, rs.runtime.transcription.enqueue, None)

    assert (folder / "metadata.json").is_file()
    assert stat.S_IMODE(folder.stat().st_mode) == 0o700
    assert stat.S_IMODE((folder / "self.wav").stat().st_mode) == 0o600


def test_library_reports_removed_audio(rs, client) -> None:
    folder = _session(
        rs,
        wavs=(),
        metadata={
            "duration_ms": 100,
            "audio_removed": True,
            "audio_removed_at": "2026-11-10T09:00:10+00:00",
        },
    )
    (folder / "transcript.md").write_text("[00:01] Ik: hallo\n", encoding="utf-8")

    rows = {row["id"]: row for row in client.get("/api/sessions").json()["sessions"]}
    assert rows[SESSION]["audio_removed"] is True
    assert client.get(f"/api/sessions/{SESSION}").json()["audio_removed"] is True


def test_library_does_not_claim_removed_audio_while_a_wav_exists(rs, client) -> None:
    folder = _session(
        rs,
        metadata={"duration_ms": 100, "audio_removed": True},
    )
    (folder / "transcript.md").write_text("[00:01] Ik: hallo\n", encoding="utf-8")

    rows = {row["id"]: row for row in client.get("/api/sessions").json()["sessions"]}
    assert rows[SESSION]["audio_removed"] is False


def test_speaker_separation_says_the_audio_is_gone(tmp_path, capsys) -> None:
    from scripts import post_process_call

    folder = tmp_path / SESSION
    folder.mkdir()
    (folder / "transcript.md").write_text("[00:01] Ik: hallo\n", encoding="utf-8")

    assert post_process_call.main([str(folder / "prospect.wav")]) == 1
    assert "no audio" in capsys.readouterr().err.lower()

    assert post_process_call.main([str(folder)]) == 1
    assert "no audio" in capsys.readouterr().err.lower()
