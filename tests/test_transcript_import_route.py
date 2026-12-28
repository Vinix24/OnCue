"""POST /api/library/import/transcript: status codes, size cap, local-only guard, nothing transcribed."""

import json

import pytest

from oncue.core.recording_library import session_status
from tests.test_notetaker_router import EVIL_ORIGIN, GOOD_ORIGIN, _client, _state

URL = "/api/library/import/transcript"
JSON_BODY = json.dumps([
    {"sentence": "Hello.", "startTime": "00:00", "endTime": "00:02", "speaker_name": "Alex Test", "speaker_id": 0},
    {"sentence": "Hi.", "startTime": "00:02", "endTime": "00:04", "speaker_name": "Robin Sample", "speaker_id": 1},
]).encode()
MD_BODY = b"# Planning\n\n**Meeting Date:** 3rd Dec, 2026 - 9:15 AM\n\n---\n\n**Alex Test** *[00:00]*: Hello.\n"


def headers(content_type="application/json"):
    return {"content-type": content_type, **GOOD_ORIGIN}


def post(client, body, name="call.json", head=None):
    return client.post(URL, params={"name": name} if name else {}, content=body, headers=head or headers())


@pytest.fixture
def env(tmp_path):
    queued = []
    state = _state(tmp_path, enqueue_transcription=lambda d, loop: queued.append(d))
    return _client(state), state.sessions_dir(), queued


def folders(sessions):
    return sorted(p.name for p in sessions.iterdir())


@pytest.mark.parametrize("body,name,ctype", [
    (JSON_BODY, "call.json", "application/json"),
    (MD_BODY, "call.md", "text/markdown"),
    (MD_BODY, "call.txt", "text/plain; charset=utf-8"),
    (JSON_BODY, "call.bin", "application/octet-stream"),
])
def test_valid_file_is_201_ready_and_nothing_is_queued(env, body, name, ctype):
    client, sessions, queued = env
    response = post(client, body, name, headers(ctype))
    assert response.status_code == 201
    sid = response.json()["session_id"]
    assert folders(sessions) == [sid] and queued == []
    assert session_status(sessions / sid, None) == "ready"


def test_import_works_without_a_transcription_queue(tmp_path):
    state = _state(tmp_path, enqueue_transcription=None)
    assert post(_client(state), JSON_BODY).status_code == 201


def test_refused_file_is_400_with_reason_code_and_leaves_nothing(env):
    client, sessions, queued = env
    response = post(client, b"[]")
    assert response.status_code == 400 and response.json()["detail"] == "no_segments"
    assert post(client, b"plain words").json()["detail"] == "unknown_format"
    assert post(client, b"\xff\xfe").json()["detail"] == "invalid_encoding"
    assert folders(sessions) == [] and queued == []


@pytest.mark.parametrize("name", ["../x.json", "a/b.json", "/etc/x", "x\x00.json", "", ".."])
def test_path_like_or_missing_name_is_400(env, name):
    client, sessions, _ = env
    assert post(client, JSON_BODY, name).status_code == 400
    assert folders(sessions) == []


def test_body_over_cap_is_413_declared_and_streamed(env, monkeypatch):
    client, sessions, queued = env
    monkeypatch.setenv("NOTETAKER_TRANSCRIPT_IMPORT_MAX_BYTES", "100")
    assert post(client, JSON_BODY + b" " * 200).status_code == 413
    chunks = (b" " * 40 for _ in range(10))  # no content-length: the stream itself is cut off
    assert post(client, chunks).status_code == 413
    assert folders(sessions) == [] and queued == []


def test_invalid_cap_setting_is_a_visible_error(env, monkeypatch):
    client, _, _ = env
    monkeypatch.setenv("NOTETAKER_TRANSCRIPT_IMPORT_MAX_BYTES", "0")
    with pytest.raises(ValueError):
        post(client, JSON_BODY)


@pytest.mark.parametrize("ctype", ["audio/wav", "application/xml", "", "image/png"])
def test_other_content_type_is_415(env, ctype):
    client, sessions, _ = env
    assert post(client, JSON_BODY, head=headers(ctype)).status_code == 415
    assert folders(sessions) == []


def test_non_local_requests_are_refused(env, tmp_path):
    remote = _client(_state(tmp_path / "r", enqueue_transcription=None), host="8.8.8.8")
    assert post(remote, JSON_BODY).status_code == 403
    foreign = _client(_state(tmp_path / "f", enqueue_transcription=None))
    assert post(foreign, JSON_BODY, head={"content-type": "application/json", **EVIL_ORIGIN}).status_code == 403
    assert folders(tmp_path / "r" / "sessions") == [] and folders(tmp_path / "f" / "sessions") == []
