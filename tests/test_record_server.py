"""The one server's notetaker: shared state, auto-transcribe, transcript endpoint, guards."""

# ruff: noqa: F811  (fixtures come from tests.one_server and are used as arguments)
from __future__ import annotations

import json
import logging
import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.testclient import WebSocketDenialResponse
from starlette.websockets import WebSocketDisconnect

from oncue.notetaker import api as nt_api
from oncue.notetaker import i18n as nt_i18n
from oncue.notetaker.sessions import session_tap_notes
from oncue.server import transcription as server_transcription
from tests.one_server import (  # noqa: F401  (client and rs are fixtures)
    BASE,
    EVIL_ORIGIN,
    GOOD_ORIGIN,
    PORT,
    SESSION_ID,
    WS_GOOD,
    WS_HOST,
    FakeBackend,
    FakeEngine,
    _write_wav,
    can_reveal,
    client,
    jobs,
    recv_until,
    rs,
    use_backend,
)

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_levels_reach_every_client_including_one_that_connects_mid_recording(rs, client) -> None:
    with client.websocket_connect("/ws", headers=WS_GOOD) as first:
        assert first.receive_json()["phase"] == "idle"
        first.send_json({"action": "start", "mic": None})
        recv_until(first, lambda m: m["type"] == "level")

        with client.websocket_connect("/ws", headers=WS_GOOD) as second:
            hello = second.receive_json()
            assert hello["type"] == "state"
            assert hello["phase"] == "recording"
            assert hello["elapsed_s"] == pytest.approx(12.3)

            level_second = recv_until(second, lambda m: m["type"] == "level")
            level_first = recv_until(first, lambda m: m["type"] == "level")
            for level in (level_first, level_second):
                assert level["recording"] is True
                assert {s["label"] for s in level["streams"]} == {"prospect", "self"}

            second.send_json({"action": "stop"})
            recv_until(first, lambda m: m["type"] == "stopped")
        jobs(rs).join()


def test_stop_transcribes_and_writes_labeled_transcript(rs, client, monkeypatch) -> None:
    backend = use_backend(
        monkeypatch,
        FakeBackend(
            {
                "self": [{"start": 1.0, "end": 3.0, "text": "Goedemiddag, met Vincent."}],
                "prospect": [{"start": 65.0, "end": 68.0, "text": "Dag, ik heb een vraag over de prijs."}],
            }
        ),
    )
    with client.websocket_connect("/ws", headers=WS_GOOD) as ws:
        ws.receive_json()
        ws.send_json({"action": "start", "mic": None})
        recv_until(ws, lambda m: m["type"] == "state" and m["phase"] == "recording")
        ws.send_json({"action": "stop"})
        final = recv_until(ws, lambda m: m["type"] == "state" and m["phase"] in ("ready", "failed"))

    assert final["phase"] == "ready"
    assert final["session"] == SESSION_ID
    transcript = (FakeEngine.session_dir / "transcript.md").read_text(encoding="utf-8")
    assert "Datum: 2026-11-08" in transcript
    assert "Starttijd: 14:03" in transcript
    assert "Duur: 12:34" in transcript
    assert "[00:01] Ik: Goedemiddag, met Vincent." in transcript
    assert "[01:05] Gesprekspartner: Dag, ik heb een vraag over de prijs." in transcript
    assert backend.stopped is True
    assert not (FakeEngine.session_dir / "transcript.md.tmp").exists()


def test_english_language_uses_you_and_other(rs, monkeypatch) -> None:
    session = Path(rs.OUT_DIR) / SESSION_ID
    session.mkdir()
    _write_wav(session / "self.wav")
    _write_wav(session / "prospect.wav")
    use_backend(
        monkeypatch,
        FakeBackend(
            {
                "self": [{"start": 0.0, "end": 2.0, "text": "Hello there."}],
                "prospect": [{"start": 5.0, "end": 7.0, "text": "Hi, thanks for calling."}],
            }
        ),
    )
    monkeypatch.setattr(nt_i18n, "language", lambda: "en")

    rs.transcribe_session_dir(session)

    transcript = (session / "transcript.md").read_text(encoding="utf-8")
    assert "Start time: 14:03" in transcript
    assert "[00:00] Me: Hello there." in transcript
    assert "[00:05] Other: Hi, thanks for calling." in transcript


def test_default_labels_of_other_callers_are_untouched() -> None:
    from oncue.modules.transcriber.postcall import DEFAULT_LABELS

    assert DEFAULT_LABELS["self"] == "JIJ"
    assert DEFAULT_LABELS["prospect"] == "PROSPECT"


def test_silent_recording_still_writes_a_transcript(rs, monkeypatch) -> None:
    session = Path(rs.OUT_DIR) / SESSION_ID
    session.mkdir()
    _write_wav(session / "self.wav")
    use_backend(monkeypatch, FakeBackend({}))

    path = rs.transcribe_session_dir(session)

    assert "(Geen spraak herkend.)" in path.read_text(encoding="utf-8")


def test_failing_backend_reports_failed_state_and_logs(rs, client, monkeypatch, caplog) -> None:
    use_backend(monkeypatch, FakeBackend(error=RuntimeError("whisper binary not found")))
    caplog.set_level(logging.ERROR, logger="oncue.record_server")
    with client.websocket_connect("/ws", headers=WS_GOOD) as ws:
        ws.receive_json()
        ws.send_json({"action": "start", "mic": None})
        recv_until(ws, lambda m: m["type"] == "state" and m["phase"] == "recording")
        ws.send_json({"action": "stop"})
        final = recv_until(ws, lambda m: m["type"] == "state" and m["phase"] in ("ready", "failed"))

    assert final["phase"] == "failed"
    assert final["reason"] == "RuntimeError: whisper binary not found"
    assert not (FakeEngine.session_dir / "transcript.md").exists()
    failures = [r for r in caplog.records if "Transcription of" in r.getMessage()]
    assert failures and failures[0].exc_info is not None


def test_session_without_wavs_fails_loudly(rs) -> None:
    session = Path(rs.OUT_DIR) / SESSION_ID
    session.mkdir()
    with pytest.raises(RuntimeError, match="Geen opname"):
        rs.transcribe_session_dir(session)


def test_client_connecting_after_failure_sees_latest_result(rs, client, monkeypatch) -> None:
    use_backend(monkeypatch, FakeBackend(error=RuntimeError("boom")))
    with client.websocket_connect("/ws", headers=WS_GOOD) as ws:
        ws.receive_json()
        ws.send_json({"action": "start", "mic": None})
        recv_until(ws, lambda m: m["type"] == "state" and m["phase"] == "recording")
        ws.send_json({"action": "stop"})
        recv_until(ws, lambda m: m["type"] == "state" and m["phase"] == "failed")

    with client.websocket_connect("/ws", headers=WS_GOOD) as late:
        hello = late.receive_json()
    assert hello["phase"] == "failed"
    assert hello["reason"] == "RuntimeError: boom"


def test_transcriptions_run_one_at_a_time_and_during_a_new_recording(rs, monkeypatch) -> None:
    import threading

    running = 0
    peak = 0
    guard = threading.Lock()
    gate = threading.Event()

    def fake_transcribe(session_dir: Path, _progress=None) -> Path:
        nonlocal running, peak
        with guard:
            running += 1
            peak = max(peak, running)
        gate.wait(timeout=5)
        with guard:
            running -= 1
        return session_dir / "transcript.md"

    monkeypatch.setattr(server_transcription, "transcribe_session_dir", fake_transcribe)

    class _Loop:
        def is_closed(self) -> bool:
            return True

    monkeypatch.setattr(rs.runtime.transcription, "_publish", lambda _loop: None)
    for name in ("a", "b", "c"):
        rs.runtime.transcription.enqueue(Path(rs.OUT_DIR) / name, _Loop())
    assert rs.runtime.state_message()["phase"] == "transcribing"
    assert rs.runtime.state_message()["transcribing"] == 3
    gate.set()
    jobs(rs).join()

    assert peak == 1
    assert rs.runtime.state_message()["transcribing"] == 0


def test_transcript_endpoint_serves_the_session_transcript(rs, client) -> None:
    session = Path(rs.OUT_DIR) / SESSION_ID
    session.mkdir()
    (session / "transcript.md").write_text("# Transcript\n", encoding="utf-8")

    res = client.get("/transcript", params={"session": SESSION_ID})

    assert res.status_code == 200
    assert res.text == "# Transcript\n"
    assert res.headers["content-type"].startswith("text/plain")


def test_transcript_endpoint_404_when_not_written_yet(rs, client) -> None:
    (Path(rs.OUT_DIR) / SESSION_ID).mkdir()
    assert client.get("/transcript", params={"session": SESSION_ID}).status_code == 404


@pytest.mark.parametrize(
    "session",
    ["..", "../secret", "../../etc", "/etc", "a/b", "..%2f..", "", ".hidden/..", "20261108-140300/.."],
)
def test_transcript_endpoint_rejects_ids_that_escape_the_sessions_dir(rs, client, tmp_path, session) -> None:
    (tmp_path / "secret").mkdir()
    (tmp_path / "secret" / "transcript.md").write_text("geheim", encoding="utf-8")
    (tmp_path / "transcript.md").write_text("geheim", encoding="utf-8")

    res = client.get("/transcript", params={"session": session})

    assert res.status_code in (400, 404)
    assert "geheim" not in res.text


def test_transcript_endpoint_rejects_symlink_out_of_sessions_dir(rs, client, tmp_path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "transcript.md").write_text("geheim", encoding="utf-8")
    (Path(rs.OUT_DIR) / "linked").symlink_to(outside, target_is_directory=True)

    res = client.get("/transcript", params={"session": "linked"})

    assert res.status_code == 404
    assert "geheim" not in res.text


def test_transcript_endpoint_requires_a_session(rs, client) -> None:
    assert client.get("/transcript").status_code == 400


def test_transcript_endpoint_is_localhost_only(rs) -> None:
    session = Path(rs.OUT_DIR) / SESSION_ID
    session.mkdir()
    (session / "transcript.md").write_text("x", encoding="utf-8")
    with TestClient(rs.app, base_url=BASE, client=("203.0.113.9", 50000)) as remote:
        assert remote.get("/transcript", params={"session": SESSION_ID}).status_code == 403
        assert remote.post("/reveal", headers=GOOD_ORIGIN, json={"session": SESSION_ID}).status_code == 403


def test_reveal_rejects_ids_that_escape_the_sessions_dir(rs, client, monkeypatch) -> None:
    can_reveal(rs, monkeypatch, True)
    calls: list = []
    monkeypatch.setattr(nt_api.subprocess, "run", lambda *a, **k: calls.append(a))

    for session in ("..", "../x", "/etc"):
        assert client.post("/reveal", headers=GOOD_ORIGIN, json={"session": session}).status_code in (400, 404)
    assert calls == []


def test_reveal_runs_open_r_on_the_transcript(rs, client, monkeypatch) -> None:
    can_reveal(rs, monkeypatch, True)
    session = Path(rs.OUT_DIR) / SESSION_ID
    session.mkdir()
    (session / "transcript.md").write_text("x", encoding="utf-8")
    calls: list = []
    monkeypatch.setattr(nt_api.subprocess, "run", lambda cmd, **k: calls.append(cmd))

    res = client.post("/reveal", headers=GOOD_ORIGIN, json={"session": SESSION_ID})

    assert res.status_code == 200
    assert calls == [["open", "-R", str((session / "transcript.md").resolve())]]


def test_reveal_is_unavailable_off_macos(rs, client, monkeypatch) -> None:
    can_reveal(rs, monkeypatch, False)
    (Path(rs.OUT_DIR) / SESSION_ID).mkdir()
    assert client.post("/reveal", headers=GOOD_ORIGIN, json={"session": SESSION_ID}).status_code == 404


def _refused_websocket(client, headers) -> None:
    with pytest.raises((WebSocketDisconnect, WebSocketDenialResponse)):
        with client.websocket_connect("/ws", headers=headers) as ws:
            ws.send_json({"action": "start", "mic": None})
            ws.receive_json()


def test_websocket_with_foreign_origin_is_refused_and_cannot_record(rs, client) -> None:
    for origin in ("http://evil.example", "http://127.0.0.1:9999", f"https://127.0.0.1:{PORT}", "null"):
        _refused_websocket(client, {"origin": origin, **WS_HOST})
    assert rs.state.recording.engine is None
    assert rs.state.clients == set()


def test_websocket_allows_localhost_origin_and_no_origin(rs, client) -> None:
    for headers in ({"origin": f"http://localhost:{PORT}"}, {"origin": BASE}, {}):
        headers = {**headers, **WS_HOST}
        with client.websocket_connect("/ws", headers=headers) as ws:
            assert ws.receive_json()["type"] == "state"


@pytest.mark.parametrize("path", ["/", "/bar", "/status", "/transcript?session=" + SESSION_ID])
def test_foreign_host_is_refused_for_get_routes(rs, path) -> None:
    session = Path(rs.OUT_DIR) / SESSION_ID
    session.mkdir()
    (session / "transcript.md").write_text("x", encoding="utf-8")
    with TestClient(rs.app, base_url=f"http://rebind.example:{PORT}", client=("127.0.0.1", 50000)) as c:
        assert c.get(path).status_code == 400


def test_foreign_host_is_refused_for_reveal_and_websocket(rs, monkeypatch) -> None:
    can_reveal(rs, monkeypatch, True)
    (Path(rs.OUT_DIR) / SESSION_ID).mkdir()
    with TestClient(rs.app, base_url=f"http://rebind.example:{PORT}", client=("127.0.0.1", 50000)) as c:
        res = c.post("/reveal", headers=GOOD_ORIGIN, json={"session": SESSION_ID})
        assert res.status_code == 400
        _refused_websocket(c, {"host": f"rebind.example:{PORT}"})
    assert rs.state.recording.engine is None


def test_localhost_host_is_accepted(rs) -> None:
    with TestClient(rs.app, base_url=f"http://localhost:{PORT}", client=("127.0.0.1", 50000)) as c:
        assert c.get("/").status_code == 200


def test_reveal_rejects_foreign_origin(rs, client, monkeypatch) -> None:
    can_reveal(rs, monkeypatch, True)
    (Path(rs.OUT_DIR) / SESSION_ID).mkdir()
    calls: list = []
    monkeypatch.setattr(nt_api.subprocess, "run", lambda *a, **k: calls.append(a))
    res = client.post("/reveal", headers=EVIL_ORIGIN, json={"session": SESSION_ID})
    assert res.status_code == 403
    assert calls == []


def test_reveal_rejects_non_json_content_type(rs, client, monkeypatch) -> None:
    can_reveal(rs, monkeypatch, True)
    (Path(rs.OUT_DIR) / SESSION_ID).mkdir()
    calls: list = []
    monkeypatch.setattr(nt_api.subprocess, "run", lambda *a, **k: calls.append(a))
    body = json.dumps({"session": SESSION_ID})
    for content_type in ("text/plain", "application/x-www-form-urlencoded", None):
        headers = {"content-type": content_type} if content_type else {}
        res = client.post("/reveal", headers=headers, content=body)
        assert res.status_code == 415
    assert calls == []


def test_reveal_without_origin_header_is_allowed(rs, client, monkeypatch) -> None:
    can_reveal(rs, monkeypatch, True)
    session = Path(rs.OUT_DIR) / SESSION_ID
    session.mkdir()
    monkeypatch.setattr(nt_api.subprocess, "run", lambda *a, **k: None)
    assert client.post("/reveal", json={"session": SESSION_ID}).status_code == 200


def test_bar_page_is_served_locally_and_names_the_websocket(rs, client) -> None:
    res = client.get("/bar")
    assert res.status_code == 200
    assert res.headers["content-type"].startswith("text/html")
    assert "/ws" in res.text


def test_bar_is_refused_for_a_remote_client(rs) -> None:
    with TestClient(rs.app, base_url=BASE, client=("203.0.113.9", 50000)) as remote:
        assert remote.get("/bar").status_code == 403


def test_status_reports_an_idle_server(rs, client) -> None:
    res = client.get("/status")
    assert res.status_code == 200
    assert res.json() == {
        "app": "oncue",
        "phase": "idle",
        "elapsed_s": 0.0,
        "paused": False,
        "session": None,
        "coach": {"on": False, "armed": False, "session": None, "arm_reason": None},
        "silence_prompt": None,
        "pid": os.getpid(),
    }


def test_status_reports_a_recording_in_progress(rs, client) -> None:
    with client.websocket_connect("/ws", headers=WS_GOOD) as ws:
        ws.receive_json()
        ws.send_json({"action": "start", "mic": None})
        recv_until(ws, lambda m: m["type"] == "state" and m["phase"] == "recording")
        body = client.get("/status").json()
        assert body["phase"] == "recording"
        assert body["elapsed_s"] == pytest.approx(12.3)
        ws.send_json({"action": "stop"})
        recv_until(ws, lambda m: m["type"] == "stopped")
    jobs(rs).join()


def test_status_origin_rule_matches_reveal(rs, client) -> None:
    assert client.get("/status", headers=EVIL_ORIGIN).status_code == 403
    assert client.get("/status", headers=GOOD_ORIGIN).status_code == 200
    assert client.get("/status").status_code == 200


def test_status_is_refused_for_a_remote_client(rs) -> None:
    with TestClient(rs.app, base_url=BASE, client=("203.0.113.9", 50000)) as remote:
        assert remote.get("/status").status_code == 403
        assert remote.get("/status", headers=GOOD_ORIGIN).status_code == 403


def test_state_message_keys_are_unchanged(rs, client) -> None:
    with client.websocket_connect("/ws", headers=WS_GOOD) as ws:
        state = ws.receive_json()
        assert state["pending_consent"] is None
        assert set(state) == {
            "type",
            "phase",
            "pending_consent",
            "elapsed_s",
            "directory",
            "transcribing",
            "transcription_progress",
            "waiting_for_model",
            "session",
            "reason",
            "can_reveal",
            "paused",
            "markers",
            "tap",
            "auto_stop_s",
            "coach",
            "silence_prompt",
        }


def test_silence_stops_the_recording_like_the_stop_button(rs, client, monkeypatch) -> None:
    use_backend(monkeypatch, FakeBackend({"self": [{"start": 1.0, "end": 3.0, "text": "Tot ziens."}]}))
    monkeypatch.setattr(FakeEngine, "auto_stop_s", 120)
    with client.websocket_connect("/ws", headers=WS_GOOD) as ws:
        ws.receive_json()
        ws.send_json({"action": "start", "mic": None})  # no stop is sent: silence ends it
        stopped = recv_until(ws, lambda m: m["type"] == "stopped")
        final = recv_until(ws, lambda m: m["type"] == "state" and m["phase"] in ("ready", "failed"))
    assert stopped["auto_stop_s"] == 120
    assert final["phase"] == "ready"
    assert final["auto_stop_s"] == 120
    transcript = (FakeEngine.session_dir / "transcript.md").read_text(encoding="utf-8")
    assert transcript.rstrip().endswith("[12:34] (Opname automatisch gestopt na 120 s stilte)")


def _state_after(ws, action: str, settled=lambda m: True) -> dict:
    """The one server publishes one more state after a start; wait for the one that shows the action."""
    ws.send_json({"action": action})
    return recv_until(ws, lambda m: m["type"] == "state" and settled(m))


def test_pause_mark_and_resume_change_the_state_message(rs, client) -> None:
    with client.websocket_connect("/ws", headers=WS_GOOD) as ws:
        ws.receive_json()
        ws.send_json({"action": "start", "mic": None})
        recv_until(ws, lambda m: m["type"] == "state" and m["phase"] == "recording")
        assert _state_after(ws, "pause", lambda m: m["paused"])["paused"] is True
        assert client.get("/status").json()["paused"] is True
        marked = _state_after(ws, "mark", lambda m: m["markers"])
        assert marked["markers"] == [{"offset_ms": 12300}]
        assert _state_after(ws, "resume", lambda m: not m["paused"])["paused"] is False
        assert client.get("/status").json()["paused"] is False
        ws.send_json({"action": "stop"})
        recv_until(ws, lambda m: m["type"] == "stopped")
    jobs(rs).join()


def test_actions_that_do_not_fit_are_ignored(rs, client) -> None:
    with client.websocket_connect("/ws", headers=WS_GOOD) as ws:
        ws.receive_json()
        for action in ("pause", "resume", "mark"):
            ws.send_json({"action": action})
        ws.send_json({"action": "start", "mic": None})
        state = recv_until(ws, lambda m: m["type"] == "state" and m["phase"] == "recording")
        assert state["paused"] is False
        assert state["markers"] == []
        ws.send_json({"action": "stop"})
        recv_until(ws, lambda m: m["type"] == "stopped")
    jobs(rs).join()


def test_repeated_pause_is_ignored_when_the_engine_refuses(rs, client) -> None:
    with client.websocket_connect("/ws", headers=WS_GOOD) as ws:
        ws.receive_json()
        ws.send_json({"action": "start", "mic": None})
        recv_until(ws, lambda m: m["type"] == "state" and m["phase"] == "recording")
        _state_after(ws, "pause", lambda m: m["paused"])
        ws.send_json({"action": "pause"})
        assert _state_after(ws, "resume", lambda m: not m["paused"])["paused"] is False
        ws.send_json({"action": "stop"})
        recv_until(ws, lambda m: m["type"] == "stopped")
    jobs(rs).join()


@pytest.mark.audio_fixture
def test_real_whisper_cpp_transcribes_a_recorded_session(rs, tmp_path) -> None:
    """Needs a built whisper.cpp binary and a model from .env plus a real session."""
    sessions = sorted(p for p in (REPO_ROOT / "data" / "sessions").glob("*") if (p / "self.wav").exists())
    if not sessions:
        pytest.skip("no recorded session available")
    target = tmp_path / sessions[-1].name
    target.mkdir()
    for wav in sessions[-1].glob("*.wav"):
        (target / wav.name).write_bytes(wav.read_bytes())

    path = rs.transcribe_session_dir(target)

    assert path.read_text(encoding="utf-8").startswith("# ")


_MARKER_SEGMENTS = {
    "self": [{"start": 1.0, "end": 3.0, "text": "Goedemiddag."}],
    "prospect": [{"start": 65.0, "end": 68.0, "text": "Wat kost het?"}],
}


def _marker_session(rs, markers) -> Path:
    session = Path(rs.OUT_DIR) / SESSION_ID
    session.mkdir()
    _write_wav(session / "self.wav")
    _write_wav(session / "prospect.wav")
    meta = {"duration_ms": 90000}
    if markers is not None:
        meta["markers"] = [{"offset_ms": ms} for ms in markers]
    (session / "metadata.json").write_text(json.dumps(meta), encoding="utf-8")
    return session


def test_markers_from_metadata_become_lines_in_the_transcript(rs, monkeypatch) -> None:
    session = _marker_session(rs, [30000, 100000])
    use_backend(monkeypatch, FakeBackend(_MARKER_SEGMENTS))

    transcript = rs.transcribe_session_dir(session).read_text(encoding="utf-8")

    body = transcript.splitlines()[-4:]
    assert body == [
        "[00:01] Ik: Goedemiddag.",
        "Markering 00:30",
        "[01:05] Gesprekspartner: Wat kost het?",
        "Markering 01:40",
    ]


def test_session_without_markers_gives_the_same_transcript_as_before(rs, monkeypatch) -> None:
    session = _marker_session(rs, None)
    use_backend(monkeypatch, FakeBackend(_MARKER_SEGMENTS))

    transcript = rs.transcribe_session_dir(session).read_text(encoding="utf-8")

    assert "Markering" not in transcript
    assert transcript.splitlines()[-2:] == ["[00:01] Ik: Goedemiddag.", "[01:05] Gesprekspartner: Wat kost het?"]


def test_session_without_metadata_file_has_no_markers(rs, monkeypatch) -> None:
    session = Path(rs.OUT_DIR) / SESSION_ID
    session.mkdir()
    _write_wav(session / "self.wav")
    use_backend(monkeypatch, FakeBackend(_MARKER_SEGMENTS))

    transcript = rs.transcribe_session_dir(session).read_text(encoding="utf-8")

    assert "Markering" not in transcript


def test_marker_label_is_english_for_english(rs, monkeypatch) -> None:
    session = _marker_session(rs, [30000])
    use_backend(monkeypatch, FakeBackend(_MARKER_SEGMENTS))
    monkeypatch.setattr(nt_i18n, "language", lambda: "en")

    transcript = rs.transcribe_session_dir(session).read_text(encoding="utf-8")

    assert "Marker 00:30" in transcript
    assert "Markering" not in transcript


def test_enqueue_writes_the_pending_marker_before_the_job_runs(rs, monkeypatch) -> None:
    session = Path(rs.OUT_DIR) / SESSION_ID
    session.mkdir()
    monkeypatch.setattr(rs.runtime.transcription, "ensure_worker", lambda: None)
    rs.runtime.transcription.enqueue(session, None)
    assert (session / ".transcribe-pending").exists()
    assert jobs(rs).get_nowait()[0] == session


@pytest.mark.parametrize("fails", [False, True])
def test_job_end_removes_the_marker_and_records_a_failure(rs, monkeypatch, fails) -> None:
    session = Path(rs.OUT_DIR) / SESSION_ID
    session.mkdir()
    (session / ".transcribe-pending").touch()
    monkeypatch.setattr(rs.runtime.transcription, "_publish", lambda _loop: None)

    def transcribe(d: Path, _progress=None) -> Path:
        if fails:
            raise RuntimeError("whisper binary not found")
        return d / "transcript.md"

    monkeypatch.setattr(server_transcription, "transcribe_session_dir", transcribe)
    jobs(rs).put((session, None))
    jobs(rs).get_nowait()
    rs.runtime.transcription.run_job(session, None)
    assert not (session / ".transcribe-pending").exists()
    failed = session / "transcription-failed.txt"
    assert failed.exists() == fails
    if fails:
        assert failed.read_text(encoding="utf-8") == "RuntimeError: whisper binary not found\n"


def test_notetaker_labels_are_the_reports_neutral_labels():
    from oncue.core.i18n import NEUTRAL_SPEAKER_LABELS

    assert set(nt_i18n.NOTETAKER_LABELS) == set(NEUTRAL_SPEAKER_LABELS)
    for language, (own, other) in NEUTRAL_SPEAKER_LABELS.items():
        labels = nt_i18n.NOTETAKER_LABELS[language]
        assert labels["self"] == labels["mic"] == own
        assert labels["prospect"] == labels["system"] == other


def test_state_and_level_payloads_carry_the_tap_state(rs, client, monkeypatch) -> None:
    real = FakeEngine.snapshot

    def lost(self):
        return real(self).__class__(**{**real(self).__dict__, "tap_state": "lost", "tap_attempts": 2})

    monkeypatch.setattr(FakeEngine, "snapshot", lost)
    with client.websocket_connect("/ws", headers=WS_GOOD) as ws:
        assert ws.receive_json()["tap"] == {"state": "ok", "attempts": 0}
        ws.send_json({"action": "start", "mic": None})
        state = recv_until(ws, lambda m: m["type"] == "state" and m["phase"] == "recording")
        level = recv_until(ws, lambda m: m["type"] == "level")
        ws.send_json({"action": "stop"})
        recv_until(ws, lambda m: m["type"] == "stopped")
    jobs(rs).join()
    assert state["tap"] == {"state": "lost", "attempts": 2}
    assert level["tap"] == {"state": "lost", "attempts": 2}


def _tap_session(rs, tap_events) -> Path:
    session = _marker_session(rs, None)
    meta = {"duration_ms": 90000, "tap_events": tap_events}
    (session / "metadata.json").write_text(json.dumps(meta), encoding="utf-8")
    return session


def test_tap_events_become_lost_and_reattached_lines_in_the_transcript(rs, monkeypatch) -> None:
    events = [
        {"t": 30.0, "event": "lost"},
        {"t": 31.0, "event": "reattach_attempt_1"},
        {"t": 80.0, "event": "reattached"},
        {"t": 85.0, "event": "no_system_audio"},
    ]
    session = _tap_session(rs, events)
    use_backend(monkeypatch, FakeBackend(_MARKER_SEGMENTS))

    body = rs.transcribe_session_dir(session).read_text(encoding="utf-8").splitlines()[-4:]

    assert body == [
        "[00:01] Ik: Goedemiddag.",
        "[00:30] (Systeemgeluid weg, de ander is vanaf hier niet opgenomen)",
        "[01:05] Gesprekspartner: Wat kost het?",
        "[01:20] (Systeemgeluid weer opgenomen)",
    ]


def test_tap_note_text_follows_the_transcript_language(rs, monkeypatch) -> None:
    session = _tap_session(rs, [{"t": 30.0, "event": "lost"}])
    use_backend(monkeypatch, FakeBackend(_MARKER_SEGMENTS))
    monkeypatch.setattr(nt_i18n, "language", lambda: "en")

    transcript = rs.transcribe_session_dir(session).read_text(encoding="utf-8")

    assert "[00:30] (System audio lost, the other side is not recorded from here)" in transcript


@pytest.mark.parametrize("bad", [None, "x", [{"event": "lost"}], [{"t": "soon", "event": "lost"}], [None]])
def test_unreadable_tap_events_add_no_lines_and_do_not_break_the_transcript(rs, monkeypatch, bad) -> None:
    session = _tap_session(rs, bad)
    use_backend(monkeypatch, FakeBackend(_MARKER_SEGMENTS))

    transcript = rs.transcribe_session_dir(session).read_text(encoding="utf-8")

    assert "Systeemgeluid" not in transcript
    assert "[00:01] Ik: Goedemiddag." in transcript


def test_session_without_metadata_has_no_tap_notes(rs) -> None:
    assert session_tap_notes(Path(rs.OUT_DIR) / "missing", "en") == []
