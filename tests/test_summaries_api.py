"""Summary form routes: list, read and the guarded background generation job."""

from __future__ import annotations

import json
import os
import threading
import time
from typing import Any

import pytest

from oncue.core import recording_summaries as rs
from oncue.core.recording_trash import move_to_trash
from tests import test_recording_summaries as base
from tests.test_notetaker_router import EVIL_ORIGIN, GOOD_ORIGIN, _client, _state

sdk = base.sdk
SID = "20261201-100000"
OTHER = "20261201-110000"


@pytest.fixture(autouse=True)
def _provider(sdk, monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "openrouter")
    monkeypatch.setenv("LLM_MODEL", "test-model")


def _make(state, sid: str = SID, transcript: str | None = "[00:01] Me: We start in January.\n"):
    session = state.sessions_dir() / sid
    session.mkdir()
    (session / "metadata.json").write_text(json.dumps({"title": "Planning"}))
    if transcript is not None:
        (session / "transcript.md").write_text(transcript, encoding="utf-8")
    return session


@pytest.fixture
def env(tmp_path):
    state = _state(tmp_path)
    session = _make(state)
    return _client(state), state, session


def _wait(client, sid: str = SID, form: str = "short") -> dict[str, Any]:
    for _ in range(200):
        rows = client.get(f"/api/sessions/{sid}/summaries").json()["summaries"]
        job = next(row for row in rows if row["id"] == form)["job"]
        if job and job["status"] != "running":
            return job
        time.sleep(0.02)
    raise AssertionError("job did not finish")


def test_lists_the_forms_in_config_order(env):
    client, _, _ = env
    body = client.get("/api/summary-forms", headers=GOOD_ORIGIN).json()
    assert [f["id"] for f in body["forms"]] == rs.form_ids()
    assert [f["label_key"] for f in body["forms"]] == [rs.form_label_key(f) for f in rs.form_ids()]


def test_post_generates_and_get_returns_the_document(env):
    client, _, session = env
    response = client.post(f"/api/sessions/{SID}/summaries/short")
    assert response.status_code == 202
    assert response.json()["status"] == "running"
    assert _wait(client) == {"status": "done", "reason": None}
    document = client.get(f"/api/sessions/{SID}/summaries/short").json()
    assert document["form"] == "short"
    assert document["fields"]["summary"] == "Een korte samenvatting."
    rows = client.get(f"/api/sessions/{SID}/summaries").json()["summaries"]
    assert {row["id"]: row["exists"] for row in rows} == {"short": True, "full": False, "actions": False}
    assert (session / "summaries" / "short.json").is_file()


def test_second_post_returns_the_running_job_and_other_job_gets_429(env, sdk):
    client, state, _ = env
    _make(state, OTHER)
    started, release = threading.Event(), threading.Event()
    answer = sdk.reply

    def slow(kwargs):
        started.set()
        assert release.wait(5)
        return answer(kwargs)

    sdk.reply = slow
    first = client.post(f"/api/sessions/{SID}/summaries/short")
    assert started.wait(5)
    second = client.post(f"/api/sessions/{SID}/summaries/short")
    assert second.status_code == 202 and second.json() == first.json()
    busy = client.post(f"/api/sessions/{OTHER}/summaries/full")
    assert busy.status_code == 429
    assert busy.json() == {"reason": "summary_job_running"}
    assert "retry-after" in busy.headers
    release.set()
    assert _wait(client)["status"] == "done"
    assert len(sdk.calls) == 1
    assert client.post(f"/api/sessions/{OTHER}/summaries/full").status_code == 202


def test_unknown_form_is_404(env):
    client, _, _ = env
    assert client.get(f"/api/sessions/{SID}/summaries/nope").json() == {"reason": "unknown_form"}
    assert client.get(f"/api/sessions/{SID}/summaries/nope").status_code == 404
    assert client.post(f"/api/sessions/{SID}/summaries/nope").status_code == 404


def test_missing_summary_is_404(env):
    client, _, _ = env
    response = client.get(f"/api/sessions/{SID}/summaries/short")
    assert (response.status_code, response.json()) == (404, {"reason": "summary_not_found"})


@pytest.mark.parametrize("verb", ["get", "post"])
def test_unknown_or_trashed_session_is_404(env, verb):
    client, state, _ = env
    move_to_trash(state.sessions_dir(), SID)
    for sid in (SID, "20260101-000000", "%2e%2e"):
        response = getattr(client, verb)(f"/api/sessions/{sid}/summaries/short")
        assert response.status_code == 404
    assert client.get(f"/api/sessions/{SID}/summaries").status_code == 404


def test_recording_in_progress_is_409(env):
    client, _, session = env
    (session / ".recording").write_text(json.dumps({"pid": os.getpid()}))
    for response in (
        client.get(f"/api/sessions/{SID}/summaries"),
        client.get(f"/api/sessions/{SID}/summaries/short"),
        client.post(f"/api/sessions/{SID}/summaries/short"),
    ):
        assert (response.status_code, response.json()) == (409, {"reason": "recording_in_progress"})


@pytest.mark.parametrize("transcript", [None, "  \n"])
def test_no_transcript_is_409(tmp_path, transcript):
    state = _state(tmp_path)
    _make(state, transcript=transcript)
    response = _client(state).post(f"/api/sessions/{SID}/summaries/short")
    assert (response.status_code, response.json()) == (409, {"reason": "transcript_missing"})


def test_model_failure_leaves_no_file_and_hides_the_error(env, sdk):
    client, _, session = env
    sdk.error = RuntimeError("secret model text We start in January")
    assert client.post(f"/api/sessions/{SID}/summaries/short").status_code == 202
    job = _wait(client)
    assert job == {"status": "failed", "reason": "generation_failed"}
    assert not (session / "summaries" / "short.json").exists()
    assert "secret" not in client.get(f"/api/sessions/{SID}/summaries").text
    sdk.error = None
    assert client.post(f"/api/sessions/{SID}/summaries/short").status_code == 202
    assert _wait(client)["status"] == "done"


@pytest.mark.parametrize("form", ["short", "full", "actions"])
def test_no_ai_service_starts_no_job_and_writes_nothing(env, sdk, monkeypatch, form):
    client, _, session = env
    monkeypatch.setenv("LLM_PROVIDER", "none")
    response = client.post(f"/api/sessions/{SID}/summaries/{form}")
    assert (response.status_code, response.json()) == (409, {"reason": "no_ai_service"})
    assert sdk.calls == []
    assert not (session / "summaries").exists()
    row = next(r for r in client.get(f"/api/sessions/{SID}/summaries").json()["summaries"] if r["id"] == form)
    assert row["job"] is None


@pytest.mark.parametrize("content", ["{not json", json.dumps({"schema_version": 1, "form": "short", "fields": {}}),
                                     json.dumps({"schema_version": 1, "form": "short",
                                                 "fields": {"summary": 3, "action_items": "x"}})])
def test_corrupt_stored_file_is_409_not_500(env, content):
    client, _, session = env
    (session / "summaries").mkdir()
    (session / "summaries" / "short.json").write_text(content)
    response = client.get(f"/api/sessions/{SID}/summaries/short")
    assert (response.status_code, response.json()) == (409, {"reason": "summary_corrupt"})


def test_symlinked_summaries_folder_is_409(env, tmp_path):
    client, _, session = env
    (tmp_path / "elsewhere").mkdir()
    (session / "summaries").symlink_to(tmp_path / "elsewhere")
    assert client.get(f"/api/sessions/{SID}/summaries").status_code == 409
    assert client.get(f"/api/sessions/{SID}/summaries/short").status_code == 409


@pytest.mark.parametrize("method,url", [("get", "/api/summary-forms"), ("get", f"/api/sessions/{SID}/summaries"),
                                        ("get", f"/api/sessions/{SID}/summaries/short"),
                                        ("post", f"/api/sessions/{SID}/summaries/short")])
def test_non_local_requests_are_refused(env, tmp_path, method, url):
    _, state, _ = env
    assert getattr(_client(state), method)(url, headers=EVIL_ORIGIN).status_code == 403
    assert getattr(_client(state, host="10.0.0.5"), method)(url).status_code == 403
