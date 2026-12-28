"""WAV import into the library: header validation, size cap, cleanup and the local-only route."""

import sys
import wave

import pytest

from oncue.core.recording_library import library_rows
from tests.test_notetaker_router import EVIL_ORIGIN, GOOD_ORIGIN, _client, _state

URL = "/api/library/import"
WAV = {"content-type": "audio/wav", **GOOD_ORIGIN}


def make_wav(path, seconds=2, rate=16000, channels=1):
    with wave.open(str(path), "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\x01\x00" * rate * seconds * channels)
    return path.read_bytes()


def post(client, body, name="a.wav", headers=WAV):
    return client.post(URL, params={"name": name} if name else {}, content=body, headers=headers)


@pytest.fixture
def env(tmp_path):
    queued = []
    state = _state(tmp_path, enqueue_transcription=lambda d, loop: queued.append(d))
    return _client(state), state.sessions_dir(), queued, tmp_path


def folders(sessions):
    return sorted(p.name for p in sessions.iterdir())


def test_valid_wav_creates_one_enqueued_session_listed_in_library(env):
    client, sessions, queued, tmp = env
    body = make_wav(tmp / "a.wav", seconds=3)
    response = post(client, body, "Team call.wav")
    assert response.status_code == 201
    sid = response.json()["session_id"]
    assert folders(sessions) == [sid] and queued == [sessions / sid]
    assert (sessions / sid / "self.wav").read_bytes() == body
    row = library_rows(sessions, "en")[0]
    assert (row["id"], row["title"], row["duration_s"]) == (sid, "Team call", 3)


def test_invalid_audio_is_415_and_leaves_nothing(env):
    client, sessions, queued, tmp = env
    bad = [b"ID3\x04\x00" + b"\x00" * 500, b"", make_wav(tmp / "e.wav", seconds=0),
           make_wav(tmp / "f.wav")[:2000], make_wav(tmp / "r.wav", rate=44100), make_wav(tmp / "c.wav", channels=2)]
    assert [post(client, body).status_code for body in bad] == [415] * len(bad)
    assert folders(sessions) == [] and queued == []


def test_body_over_cap_is_413_and_leaves_nothing(env, monkeypatch):
    client, sessions, queued, tmp = env
    monkeypatch.setenv("NOTETAKER_IMPORT_MAX_BYTES", "1000")
    assert post(client, make_wav(tmp / "a.wav")).status_code == 413
    chunks = (b"\x00" * 400 for _ in range(10))  # no content-length: the stream itself is cut off
    assert post(client, chunks).status_code == 413
    assert folders(sessions) == [] and queued == []


@pytest.mark.parametrize("name", ["../x.wav", "a/b.wav", "a\\b.wav", "/etc/x.wav", "x\x00.wav", "", ".."])
def test_path_like_or_missing_name_is_400(env, name):
    client, sessions, queued, tmp = env
    assert post(client, make_wav(tmp / "a.wav"), name).status_code == 400
    assert folders(sessions) == [] and queued == []


def test_non_local_requests_are_refused(env, tmp_path):
    _, _, queued, tmp = env
    body = make_wav(tmp / "a.wav")
    remote = _client(_state(tmp_path / "r", enqueue_transcription=lambda d, loop: queued.append(d)), host="8.8.8.8")
    assert post(remote, body).status_code == 403
    foreign = _client(_state(tmp_path / "f", enqueue_transcription=lambda d, loop: queued.append(d)))
    assert post(foreign, body, headers={"content-type": "audio/wav", **EVIL_ORIGIN}).status_code == 403
    assert queued == []


def test_failed_import_leaves_an_existing_session_untouched(env):
    client, sessions, _, tmp = env
    first = post(client, make_wav(tmp / "a.wav")).json()["session_id"]
    before = {p.name: p.read_bytes() for p in (sessions / first).iterdir()}
    assert post(client, b"junk" * 100, "b.wav").status_code == 415
    assert folders(sessions) == [first]
    assert {p.name: p.read_bytes() for p in (sessions / first).iterdir()} == before


def test_enqueue_failure_removes_only_the_new_folder(tmp_path):
    def boom(_dir, _loop):
        raise RuntimeError("queue down")

    state = _state(tmp_path, enqueue_transcription=boom)
    sessions = state.sessions_dir()
    keep = sessions / "20261101-100000"
    keep.mkdir()
    (keep / "self.wav").write_bytes(b"x")
    with pytest.raises(RuntimeError):
        post(_client(state), make_wav(tmp_path / "a.wav"))
    assert folders(sessions) == ["20261101-100000"]
    assert (keep / "self.wav").read_bytes() == b"x"


def test_missing_sessions_directory_is_created_for_a_valid_wav(tmp_path):
    queued = []
    state = _state(tmp_path, enqueue_transcription=lambda d, loop: queued.append(d))
    sessions = state.sessions_dir()
    sessions.rmdir()
    response = post(_client(state), make_wav(tmp_path / "a.wav"))
    assert response.status_code == 201
    sid = response.json()["session_id"]
    assert folders(sessions) == [sid] and queued == [sessions / sid]


def test_empty_truncated_or_dataless_payload_is_415(env):
    client, sessions, queued, tmp = env
    body = make_wav(tmp / "a.wav", seconds=1)
    header_only = body[:40] + (40).to_bytes(4, "little")  # header declares audio, holds none
    short = body[:44 + 1000]  # header declares 32000 audio bytes, 1000 present
    no_data = body[:36] + b"LIST" + (4).to_bytes(4, "little") + b"abcd"
    bad = [header_only, short, no_data]
    assert [post(client, b).status_code for b in bad] == [415] * 3
    assert folders(sessions) == [] and queued == []


def test_staged_upload_is_owner_only_and_import_leaves_no_shared_file(env, monkeypatch):
    import os
    import stat

    from oncue.core import recording_import as imp

    client, sessions, _, tmp = env
    seen = []
    real = imp.create_import_session

    def spy(part, base, name, *args, **kwargs):
        seen.append(stat.S_IMODE(part.stat().st_mode))
        return real(part, base, name, *args, **kwargs)

    monkeypatch.setattr(imp, "create_import_session", spy)
    old = os.umask(0o022)
    try:
        response = post(client, make_wav(tmp / "a.wav"))
    finally:
        os.umask(old)
    assert response.status_code == 201 and seen == [0o600]
    session = sessions / response.json()["session_id"]
    assert stat.S_IMODE(session.stat().st_mode) == 0o700
    assert {p.name: stat.S_IMODE(p.stat().st_mode) & 0o077 for p in session.iterdir()} == {
        "self.wav": 0, "metadata.json": 0}


# --- mp3 / m4a through afconvert -------------------------------------------------------------------

M4A = b"\x00\x00\x00\x20ftypM4A \x00\x00\x00\x00" + b"\x00" * 64
MP3 = {"content-type": "audio/mpeg", **GOOD_ORIGIN}


def stand_in(monkeypatch, behaviour="ok", seen=None):
    """Replace the subprocess boundary: a fake afconvert that writes a valid 16 kHz WAV (or fails)."""
    import subprocess
    import tempfile
    from pathlib import Path

    from oncue.core import audio_convert as conv

    monkeypatch.setattr(conv.sys, "platform", "darwin")
    monkeypatch.setattr(conv.shutil, "which", lambda _n: "/usr/bin/afconvert")

    def run(args, **kwargs):
        if seen is not None:
            seen.append(args)
        if behaviour == "timeout":
            raise subprocess.TimeoutExpired(args, kwargs["timeout"])
        if behaviour == "fail":
            return subprocess.CompletedProcess(args, 1, "", "raw afconvert noise")
        with tempfile.TemporaryDirectory() as scratch:
            data = make_wav(Path(scratch) / "w.wav", seconds=2)
        Path(args[-1]).write_bytes(data)
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(conv.subprocess, "run", run)


def test_mp3_upload_is_converted_into_one_titled_enqueued_session(env, monkeypatch):
    client, sessions, queued, _ = env
    stand_in(monkeypatch)
    response = post(client, b"ID3\x04\x00" + b"\x00" * 200, "Weekly sync.mp3", MP3)
    assert response.status_code == 201
    sid = response.json()["session_id"]
    assert folders(sessions) == [sid] and queued == [sessions / sid]
    row = library_rows(sessions, "en")[0]
    assert (row["title"], row["duration_s"]) == ("Weekly sync", 2)


def test_failing_converter_is_415_undecodable_and_leaves_nothing(env, monkeypatch):
    client, sessions, queued, _ = env
    stand_in(monkeypatch, "fail")
    response = post(client, M4A, "a.m4a", {"content-type": "audio/x-m4a", **GOOD_ORIGIN})
    assert response.status_code == 415 and response.json()["detail"] == "undecodable"
    assert "noise" not in response.text
    assert folders(sessions) == [] and queued == [] and list(sessions.glob(".*")) == []


def test_converter_timeout_is_504(env, monkeypatch):
    client, sessions, queued, _ = env
    stand_in(monkeypatch, "timeout")
    response = post(client, M4A, "a.m4a", {"content-type": "audio/mp4", **GOOD_ORIGIN})
    assert response.status_code == 504 and response.json()["detail"] == "conversion_timeout"
    assert folders(sessions) == [] and queued == [] and list(sessions.glob(".*")) == []


def test_m4a_off_macos_is_415_needs_mac(env, monkeypatch):
    from oncue.core import audio_convert as conv

    client, sessions, queued, _ = env
    monkeypatch.setattr(conv.sys, "platform", "linux")
    response = post(client, M4A, "a.m4a", {"content-type": "audio/aac", **GOOD_ORIGIN})
    assert response.status_code == 415 and response.json()["detail"] == "needs_mac"
    assert folders(sessions) == [] and queued == [] and list(sessions.glob(".*")) == []


def test_every_file_written_before_the_session_is_owner_only(env, monkeypatch):
    import os
    import stat

    from oncue.core import recording_import as imp

    client, sessions, _, _ = env
    stand_in(monkeypatch)
    seen = []
    real = imp.create_import_session

    def spy(audio, base, name, *args, **kwargs):
        seen.append(stat.S_IMODE(audio.stat().st_mode))
        return real(audio, base, name, *args, **kwargs)

    monkeypatch.setattr(imp, "create_import_session", spy)
    old = os.umask(0o022)
    try:
        response = post(client, M4A, "a.m4a", {"content-type": "audio/mp4", **GOOD_ORIGIN})
    finally:
        os.umask(old)
    assert response.status_code == 201 and seen == [0o600]


def test_wav_renamed_mp3_still_takes_the_wav_path(env, monkeypatch):
    client, sessions, queued, tmp = env
    seen = []
    stand_in(monkeypatch, seen=seen)
    assert post(client, make_wav(tmp / "a.wav"), "a.mp3").status_code == 201
    assert seen == [] and len(queued) == 1


@pytest.mark.skipif(sys.platform != "darwin", reason="afconvert ships with macOS only")
def test_real_m4a_round_trip_gives_16k_mono_16bit(env):
    import subprocess

    client, sessions, queued, tmp = env
    make_wav(tmp / "src.wav", seconds=2, rate=44100, channels=2)
    subprocess.run(["afconvert", "-f", "m4af", "-d", "aac", str(tmp / "src.wav"), str(tmp / "src.m4a")], check=True)
    response = post(client, (tmp / "src.m4a").read_bytes(), "Real.m4a", {"content-type": "audio/mp4", **GOOD_ORIGIN})
    assert response.status_code == 201
    with wave.open(str(sessions / response.json()["session_id"] / "self.wav")) as w:
        assert (w.getframerate(), w.getnchannels(), w.getsampwidth()) == (16000, 1, 2)
    assert len(queued) == 1
