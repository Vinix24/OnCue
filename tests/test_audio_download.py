"""Audio export: the tracks of a session mixed into one mono 16 kHz WAV, or an .m4a where afconvert works."""

import json
import logging
import shutil
import subprocess
import sys
import tempfile
import wave
from pathlib import Path

import numpy as np
import pytest

from oncue.notetaker import audio_export
from tests import test_download_api

SID = test_download_api.SID
recording = test_download_api.recording  # the fixture, re-exported so pytest finds it here

pytestmark = pytest.mark.usefixtures("no_afconvert", "private_tmp")


@pytest.fixture
def no_afconvert(monkeypatch):
    monkeypatch.setattr(audio_export, "_afconvert_path", lambda: None)


@pytest.fixture
def private_tmp(tmp_path, monkeypatch):
    """Work dirs land in a per-test folder, so parallel workers never see each other's."""
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(scratch))


def write_wav(path: Path, samples) -> None:
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(16000)
        out.writeframes(np.asarray(samples, dtype="<i2").tobytes())


def read_wav(data: bytes, tmp_path: Path) -> np.ndarray:
    path = tmp_path / "out.wav"
    path.write_bytes(data)
    with wave.open(str(path), "rb") as src:
        assert (src.getnchannels(), src.getsampwidth(), src.getframerate()) == (1, 2, 16000)
        return np.frombuffer(src.readframes(src.getnframes()), dtype="<i2")


def get_audio(client):
    return client.get(f"/api/sessions/{SID}/audio")


def work_dirs() -> set[str]:
    return {p.name for p in Path(tempfile.gettempdir()).glob("oncue-audio-*")}  # the private_tmp folder


def test_two_tracks_mix_to_the_clipped_sum_with_unequal_length(recording, tmp_path):
    client, session, _ = recording
    long_track = np.concatenate([np.full(20000, 30000), np.full(5000, -20000), np.arange(100)])
    short_track = np.concatenate([np.full(20000, 10000), np.full(5000, -20000)])
    write_wav(session / "self.wav", short_track)
    write_wav(session / "prospect.wav", long_track)
    response = get_audio(client)
    assert response.status_code == 200
    assert response.headers["content-type"] == "audio/wav"
    assert response.headers["content-disposition"] == 'attachment; filename="2026-12-01-Planning-audio.wav"'
    assert response.headers["cache-control"] == "no-store"
    expected = np.clip(np.pad(short_track, (0, len(long_track) - len(short_track))).astype(np.int32)
                       + long_track, -32768, 32767)
    assert (expected == 32767).any() and (expected == -32768).any()
    assert np.array_equal(read_wav(response.content, tmp_path), expected)


@pytest.mark.parametrize("label", ["self", "prospect"])
def test_one_track_exports_that_track(recording, tmp_path, label):
    client, session, _ = recording
    samples = np.arange(-500, 32000, 7)
    write_wav(session / f"{label}.wav", samples)
    assert np.array_equal(read_wav(get_audio(client).content, tmp_path), samples)


def test_a_late_track_already_holds_its_leading_silence_so_no_offset_is_applied(recording, tmp_path):
    # RecorderEngine._retry_failed_streams writes the zero frames up to late_start_ms into the WAV itself.
    client, session, _ = recording
    lead = np.zeros(8000)
    late = np.concatenate([lead, np.full(8000, 700)])
    early = np.full(16000, 100)
    write_wav(session / "self.wav", early)
    write_wav(session / "prospect.wav", late)
    (session / "metadata.json").write_text(json.dumps({"title": "Planning", "late_start_ms": {"prospect": 500}}))
    mixed = read_wav(get_audio(client).content, tmp_path)
    assert len(mixed) == 16000
    assert np.array_equal(mixed, early + late)


def test_unknown_session_and_busy_recording(recording):
    client, session, _ = recording
    write_wav(session / "self.wav", [1, 2, 3])
    assert client.get("/api/sessions/20200101-000000/audio").status_code == 404
    (session / ".recording").write_text("{}")
    assert get_audio(client).status_code == 409


@pytest.mark.parametrize("removed", [True, False])
def test_removed_or_missing_audio_is_404_audio_removed(recording, removed):
    client, session, _ = recording
    (session / "metadata.json").write_text(json.dumps({"title": "Planning", "audio_removed": removed}))
    response = get_audio(client)
    assert (response.status_code, response.json()["detail"]) == (404, "audio_removed")


def test_unreadable_track_is_a_visible_500_and_leaves_no_work_dir(recording):
    client, session, _ = recording
    before = work_dirs()
    (session / "self.wav").write_bytes(b"not a wav")
    assert get_audio(client).status_code == 500
    assert work_dirs() == before


def test_a_track_in_another_format_is_refused(recording):
    client, session, _ = recording
    with wave.open(str(session / "self.wav"), "wb") as out:
        out.setnchannels(2)
        out.setsampwidth(2)
        out.setframerate(44100)
        out.writeframes(bytes(400))
    assert get_audio(client).status_code == 500


def test_work_dir_is_removed_after_the_response(recording):
    client, session, _ = recording
    write_wav(session / "self.wav", [1, 2, 3])
    before = work_dirs()
    assert get_audio(client).status_code == 200
    assert work_dirs() == before
    assert sorted(p.name for p in session.iterdir() if p.suffix != ".wav") == ["metadata.json", "transcript.md"]


def test_work_dir_is_removed_when_the_mix_fails_unexpectedly(recording, monkeypatch):
    client, session, _ = recording
    write_wav(session / "self.wav", [1, 2, 3])

    def boom(*_args):
        raise RuntimeError("boom")

    monkeypatch.setattr(audio_export, "mix_tracks", boom)
    before = work_dirs()
    with pytest.raises(RuntimeError):
        get_audio(client)
    assert work_dirs() == before


@pytest.fixture
def fake_afconvert(monkeypatch):
    monkeypatch.setattr(audio_export, "_afconvert_path", lambda: "/usr/bin/afconvert")


@pytest.mark.parametrize("failure", ["exit", "timeout", "oserror", "empty"])
def test_a_failing_afconvert_falls_back_to_the_wav(recording, fake_afconvert, monkeypatch, failure):
    client, session, _ = recording
    write_wav(session / "self.wav", [5, 6, 7])

    def run(cmd, **kwargs):
        assert kwargs["timeout"] == audio_export.AFCONVERT_TIMEOUT_S
        assert cmd[1:5] == ["-f", "m4af", "-d", "aac"]
        if failure == "timeout":
            raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])
        if failure == "oserror":
            raise OSError("gone")
        if failure == "empty":
            Path(cmd[-1]).write_bytes(b"")
        return subprocess.CompletedProcess(cmd, 1 if failure == "exit" else 0, b"", b"")

    monkeypatch.setattr(audio_export.subprocess, "run", run)
    before = work_dirs()
    response = get_audio(client)
    assert response.status_code == 200
    assert response.headers["content-type"] == "audio/wav"
    assert response.headers["content-disposition"].endswith('-audio.wav"')
    assert work_dirs() == before


def test_a_working_afconvert_gives_an_m4a_with_the_right_name_and_type(recording, fake_afconvert, monkeypatch):
    client, session, _ = recording
    write_wav(session / "self.wav", [5, 6, 7])
    monkeypatch.setattr(audio_export.subprocess, "run",
                        lambda cmd, **kw: (Path(cmd[-1]).write_bytes(b"m4a-bytes"),
                                           subprocess.CompletedProcess(cmd, 0, b"", b""))[1])
    response = get_audio(client)
    assert response.headers["content-type"] == "audio/mp4"
    assert response.headers["content-disposition"] == 'attachment; filename="2026-12-01-Planning-audio.m4a"'
    assert response.content == b"m4a-bytes"


@pytest.mark.skipif(sys.platform != "darwin" or shutil.which("afconvert") is None or shutil.which("afinfo") is None,
                    reason="afconvert and afinfo are macOS only")
def test_afconvert_returns_a_real_m4a(recording, monkeypatch, tmp_path):
    monkeypatch.undo()  # the module-wide no_afconvert patch off: use the real tool
    client, session, _ = recording
    write_wav(session / "self.wav", (np.sin(np.arange(32000) / 20) * 8000).astype(np.int16))
    response = get_audio(client)
    assert response.headers["content-type"] == "audio/mp4"
    out = tmp_path / "out.m4a"
    out.write_bytes(response.content)
    info = subprocess.run(["afinfo", str(out)], capture_output=True, text=True, check=True).stdout
    assert "aac" in info.lower()


def test_no_title_in_the_logs(recording, caplog):
    client, session, _ = recording
    (session / "self.wav").write_bytes(b"not a wav")
    with caplog.at_level(logging.DEBUG):
        get_audio(client)
        write_wav(session / "self.wav", [1, 2, 3])
        get_audio(client)
    assert "audio export" in caplog.text
    assert "Planning" not in caplog.text
