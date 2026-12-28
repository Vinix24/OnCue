"""First-start wizard: state file, recording gate, endpoints and i18n texts."""

# ruff: noqa: F811  (fixtures come from tests.one_server and are used as arguments)
from __future__ import annotations

import datetime as dt
import json
import os
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient

from oncue.core import first_start
from oncue.notetaker import first_start_api as nt_first_start
from oncue.notetaker import i18n as nt_i18n
from tests.one_server import PORT, WS_GOOD, recv_until
from tests.one_server import rs as one_server  # noqa: F401  (a fixture)

REPO_ROOT = Path(__file__).resolve().parent.parent
BASE = f"http://127.0.0.1:{PORT}"
JSON_HEADERS = {"origin": BASE, "content-type": "application/json"}
STATE_JSON = (
    '{"privacy_version": 1, "privacy_accepted_at": "2026-11-01T10:00:00+00:00", '
    '"completed_at": "2026-11-01T10:00:01+00:00"}'
)


# --- the state file ----------------------------------------------------------


def test_missing_file_is_not_set_up(tmp_path: Path) -> None:
    state = first_start.read_state(tmp_path / "absent.json")
    assert not state.privacy_accepted and not first_start.is_complete(state)


def test_accept_privacy_is_owner_only_atomic_and_utc(tmp_path: Path) -> None:
    path = tmp_path / "first_start.json"
    state = first_start.accept_privacy(path)
    assert first_start.PRIVACY_VERSION == state.privacy_version == 1
    parsed = dt.datetime.fromisoformat(state.privacy_accepted_at)
    assert parsed.utcoffset() == dt.timedelta(0) and not first_start.is_complete(state)
    assert os.stat(path).st_mode & 0o777 == 0o600
    assert json.loads(path.read_text())["privacy_version"] == 1
    assert [p.name for p in tmp_path.iterdir() if p.name.endswith(".tmp")] == []


def test_completion_requires_an_accepted_privacy_statement(tmp_path: Path) -> None:
    path = tmp_path / "first_start.json"
    with pytest.raises(first_start.PrivacyNotAcceptedError):
        first_start.mark_completed(path)
    assert not path.exists()


def test_accept_then_complete_and_reopening_keeps_the_earlier_completion(tmp_path: Path) -> None:
    path = tmp_path / "first_start.json"
    first_start.accept_privacy(path)
    completed = first_start.mark_completed(path)
    assert first_start.is_complete(completed)
    reopened = first_start.accept_privacy(path)
    assert reopened.completed_at == completed.completed_at and first_start.is_complete(reopened)


@pytest.mark.parametrize(
    "payload",
    [
        "{not json",
        "[]",
        '{"privacy_version": 1, "privacy_accepted_at": "2026-11-01T10:00:00+00:00", "completed_at": "yesterday"}',
        '{"privacy_version": 1, "completed_at": "2026-11-01T10:00:01+00:00"}',
    ],
)
def test_unusable_state_is_never_complete_and_never_raises(tmp_path: Path, payload: str) -> None:
    path = tmp_path / "first_start.json"
    path.write_text(payload)
    assert not first_start.is_complete(first_start.read_state(path))


def test_a_failed_atomic_replace_leaves_the_previous_state(tmp_path: Path, monkeypatch) -> None:
    path = tmp_path / "first_start.json"
    path.write_text(STATE_JSON)
    before = path.read_text()

    def boom(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(first_start.os, "replace", boom)
    with pytest.raises(OSError):
        first_start.accept_privacy(path)
    assert path.read_text() == before
    assert [p.name for p in tmp_path.iterdir() if p.name.endswith(".tmp")] == []


# --- the first-start routes and the recording gate ---------------------------
# The package router is the code under test; the runner's hooks (microphone sample, tap probe,
# model state, transcription, audit writer) are controllable fakes that each test replaces.


class _QuietAudit:
    """Keep the endpoints off the developer's real audit ledger."""

    def write(self, _record: dict) -> None:
        return None


@pytest.fixture
def rs(tmp_path, monkeypatch):
    monkeypatch.setattr(nt_i18n, "language", lambda: "en")
    state_path = tmp_path / "first_start.json"
    module = SimpleNamespace(
        _voice={"recording": False, "path": None, "peak_db": None, "mean_db": None},
        get_audit_writer=_QuietAudit,
        _voice_sample_path=lambda: nt_first_start.voice_sample_path(state_path),
        _record_mic_sample=lambda *_a, **_k: {"peak_db": -20.0, "mean_db": -30.0},
        _voice_tap_probe=lambda: {"status": "ok"},
        _voice_model_state=lambda: "ready",
        _transcribe_voice_sample=lambda _path: "",
    )
    module.deps = nt_first_start.FirstStartDeps(
        state_path=lambda: state_path,
        port=lambda: PORT,
        audit_writer=lambda: module.get_audit_writer(),
        record_mic_sample=lambda path, loop: module._record_mic_sample(path, loop),
        tap_probe=lambda: module._voice_tap_probe(),
        model_state=lambda: module._voice_model_state(),
        transcribe_sample=lambda path: module._transcribe_voice_sample(path),
        voice=module._voice,
        voice_lock=threading.Lock(),
    )
    module.app = FastAPI()
    module.app.include_router(nt_first_start.build_first_start_router(module.deps))
    return module, state_path


@pytest.fixture
def server_client(one_server):
    """The one server's app, for the checks that need its recording gate and its pages."""
    with TestClient(one_server.app, base_url=BASE, client=("127.0.0.1", 50000)) as test_client:
        yield test_client


@pytest.fixture
def client(rs):
    module, _path = rs
    with TestClient(module.app, base_url=BASE, client=("127.0.0.1", 50000)) as test_client:
        yield test_client


def _sample(module) -> Path:
    sample = module._voice_sample_path()
    sample.parent.mkdir(parents=True, exist_ok=True)
    sample.write_bytes(b"RIFF")
    module._voice.update({"path": str(sample)})
    return sample


def test_api_reports_incomplete_before_setup(client) -> None:
    assert client.get("/api/first-start").json() == {
        "complete": False,
        "privacy_accepted": False,
        "privacy_version": None,
        "privacy_version_expected": 1,
        "completed_at": None,
    }


def test_privacy_and_complete_endpoints_store_the_state(rs, client) -> None:
    _module, path = rs
    assert client.post("/api/first-start/complete", headers=JSON_HEADERS, json={}).status_code == 409
    assert client.post("/api/first-start/privacy", headers=JSON_HEADERS, json={}).status_code == 200
    assert json.loads(path.read_text())["privacy_accepted_at"]
    assert client.post("/api/first-start/complete", headers=JSON_HEADERS, json={}).status_code == 200
    assert client.get("/api/first-start").json()["complete"] is True


def _audit_spy(monkeypatch, module, log: list[str], events: list[dict]) -> None:
    """Replace the audit writer with one that records the write order."""

    class Spy:
        def write(self, record: dict) -> None:
            log.append("audit")
            events.append(record)

    monkeypatch.setattr(module, "get_audit_writer", Spy)


def _logging_writer(log: list[str], real):
    def write(path):
        log.append("state")
        return real(path)

    return write


def test_privacy_completion_and_restart_are_audited_before_the_state(rs, client, monkeypatch) -> None:
    module, _path = rs
    log: list[str] = []
    events: list[dict] = []
    _audit_spy(monkeypatch, module, log, events)
    for name in ("accept_privacy", "mark_completed"):
        monkeypatch.setattr(first_start, name, _logging_writer(log, getattr(first_start, name)))
    assert client.post("/api/first-start/privacy", headers=JSON_HEADERS, json={}).status_code == 200
    assert client.post("/api/first-start/complete", headers=JSON_HEADERS, json={}).status_code == 200
    assert client.post("/api/first-start/restart", headers=JSON_HEADERS, json={}).status_code == 200

    # Each event is written before the state file it describes.
    assert log == ["audit", "state", "audit", "state", "audit"]
    assert [event["event_type"] for event in events] == [
        "first_start_privacy_accepted",
        "first_start_completed",
        "first_start_restarted",
    ]
    assert events[0]["privacy_version"] == first_start.PRIVACY_VERSION
    for event in events:
        assert event["ts"]
        assert set(event) <= {"ts", "event_type", "privacy_version"}, "no personal data in the event"


@pytest.mark.parametrize(
    "endpoint", ["/api/first-start/privacy", "/api/first-start/complete", "/api/first-start/restart"]
)
def test_a_failed_audit_write_refuses_the_decision(rs, client, monkeypatch, endpoint) -> None:
    module, path = rs
    path.write_text('{"privacy_version": 1, "privacy_accepted_at": "2026-11-01T10:00:00+00:00"}')
    before = path.read_text()

    class FailingAudit:
        def write(self, _record: dict) -> None:
            raise OSError("audit disk full")

    monkeypatch.setattr(module, "get_audit_writer", FailingAudit)
    response = client.post(endpoint, headers=JSON_HEADERS, json={})
    assert response.status_code == 500
    assert response.json()["detail"] == "OnCue could not save this step. Try again."
    assert path.read_text() == before


def test_a_refused_completion_writes_no_completion_event(rs, client, monkeypatch) -> None:
    module, _path = rs
    events: list[dict] = []
    _audit_spy(monkeypatch, module, [], events)

    assert client.post("/api/first-start/complete", headers=JSON_HEADERS, json={}).status_code == 409
    assert events == []


def test_preflight_checks_only_the_things_that_do_not_prompt(rs, client, monkeypatch) -> None:
    module, _path = rs
    from oncue.wizard import detectors

    calls: list[str] = []

    class Ok:
        ok = True
        details: dict = {}

    monkeypatch.setattr(detectors, "detect_speed", lambda: calls.append("speed") or Ok())
    monkeypatch.setattr(detectors, "detect_model", lambda: calls.append("model") or Ok())
    # The route check raises the macOS system-audio prompt; it must not run here.
    monkeypatch.setattr(detectors, "detect_route", lambda: calls.append("route") or Ok())

    data = client.post("/api/first-start/preflight", headers=JSON_HEADERS, json={}).json()
    assert calls == ["speed", "model"]
    assert "route" not in data


def test_start_is_refused_before_completion_with_the_catalogue_message(one_server, server_client, monkeypatch) -> None:
    monkeypatch.setattr(nt_i18n, "language", lambda: "en")
    one_server.first_start_file.unlink()
    with server_client.websocket_connect("/ws", headers=WS_GOOD) as ws:
        ws.receive_json()
        ws.send_json({"action": "start", "mic": None})
        error = recv_until(ws, lambda m: m["type"] == "error")
    assert error["reason"] == "Finish the first-start setup before you record."
    assert one_server.state.recording.engine is None


def test_start_is_accepted_after_completion(one_server, server_client) -> None:
    one_server.first_start_file.write_text(STATE_JSON)
    with server_client.websocket_connect("/ws", headers=WS_GOOD) as ws:
        ws.receive_json()
        ws.send_json({"action": "start", "mic": None})
        assert recv_until(ws, lambda m: m.get("phase") == "recording")["phase"] == "recording"
        ws.send_json({"action": "stop"})
        recv_until(ws, lambda m: m["type"] == "stopped")
    one_server.state.transcription.jobs.join()


@pytest.mark.parametrize(
    ("record", "tap", "expected"),
    [
        (
            PermissionError("microphone access denied"),
            {"status": "ok"},
            {"reason": "mic_denied", "settings": "microphone"},
        ),
        ({"peak_db": -80.0, "mean_db": -90.0}, {"status": "ok"}, {"reason": "mic_silent", "settings": "microphone"}),
        (
            {"peak_db": -20.0, "mean_db": -30.0},
            {"status": "failed", "settings": "system_audio"},
            {"reason": "tap_failed", "settings": "system_audio"},
        ),
    ],
)
def test_voice_record_failures_are_plain_fix_cards(rs, client, monkeypatch, record, tap, expected) -> None:
    module, _path = rs

    def recorder(*_args, **_kwargs):
        if isinstance(record, Exception):
            raise record
        return record

    monkeypatch.setattr(module, "_record_mic_sample", recorder)
    monkeypatch.setattr(module, "_voice_tap_probe", lambda: tap)
    data = client.post("/api/first-start/voice-test/record", headers=JSON_HEADERS, json={}).json()
    assert data == {"status": "failed", **expected}


def test_a_recording_failure_removes_the_partial_sample(rs, client, monkeypatch) -> None:
    module, path = rs
    sample = path.parent / "first-start-voice.wav"

    def boom(sample_path, *_args, **_kwargs):
        # The WAV was opened and partly written before the device failed.
        sample_path.parent.mkdir(parents=True, exist_ok=True)
        sample_path.write_bytes(b"RIFFpartial")
        raise OSError("microphone vanished mid-sample")

    monkeypatch.setattr(module, "_record_mic_sample", boom)
    monkeypatch.setattr(module, "_voice_tap_probe", lambda: {"status": "ok"})
    data = client.post("/api/first-start/voice-test/record", headers=JSON_HEADERS, json={}).json()
    assert data["status"] == "failed"
    assert not sample.exists()


def test_voice_record_stores_the_sample_and_transcribes_it(rs, client, monkeypatch) -> None:
    module, path = rs
    monkeypatch.setattr(module, "_record_mic_sample", lambda *a, **k: {"peak_db": -20.0, "mean_db": -30.0})
    monkeypatch.setattr(module, "_voice_tap_probe", lambda: {"status": "ok"})
    recorded = client.post("/api/first-start/voice-test/record", headers=JSON_HEADERS, json={}).json()
    assert recorded == {"status": "recorded", "peak_db": -20.0, "mean_db": -30.0, "tap": "ok"}
    sample = Path(module._voice["path"])
    sample.write_bytes(b"RIFF")
    monkeypatch.setattr(module, "_voice_model_state", lambda: "ready")
    monkeypatch.setattr(module, "_transcribe_voice_sample", lambda _path: "This is my first test with OnCue.")
    data = client.post("/api/first-start/voice-test/transcribe", headers=JSON_HEADERS, json={}).json()
    assert data == {"status": "ok", "transcript": "This is my first test with OnCue."}
    assert not sample.exists() and sample != path


def test_voice_transcribe_waits_for_the_model(rs, client, monkeypatch) -> None:
    module, _path = rs
    sample = _sample(module)
    monkeypatch.setattr(module, "_voice_model_state", lambda: "downloading")
    assert client.post("/api/first-start/voice-test/transcribe", headers=JSON_HEADERS, json={}).json() == {
        "status": "model_downloading"
    }
    assert sample.exists()


def test_voice_transcribe_empty_and_failed_model_are_fix_cards(rs, client, monkeypatch) -> None:
    module, _path = rs
    sample = _sample(module)
    monkeypatch.setattr(module, "_voice_model_state", lambda: "ready")
    monkeypatch.setattr(module, "_transcribe_voice_sample", lambda _path: "")
    endpoint = "/api/first-start/voice-test/transcribe"
    assert client.post(endpoint, headers=JSON_HEADERS, json={}).json() == {"status": "empty"}
    assert not sample.exists()
    sample.write_bytes(b"RIFF")
    module._voice.update({"path": str(sample)})
    monkeypatch.setattr(module, "_voice_model_state", lambda: "failed")
    assert client.post(endpoint, headers=JSON_HEADERS, json={}).json() == {
        "status": "failed",
        "reason": "model_failed",
    }
    assert not sample.exists(), "a failed model must not leave the voice sample on disk"


def test_voice_transcribe_failure_stays_visible(rs, client, monkeypatch) -> None:
    module, _path = rs
    _sample(module)
    monkeypatch.setattr(module, "_voice_model_state", lambda: "ready")

    def boom(_path):
        raise RuntimeError("whisper binary missing")

    monkeypatch.setattr(module, "_transcribe_voice_sample", boom)
    data = client.post("/api/first-start/voice-test/transcribe", headers=JSON_HEADERS, json={}).json()
    assert data == {"status": "failed", "reason": "transcribe_failed"}


DISCARD = "/api/first-start/voice-test/discard"


@pytest.mark.parametrize("known", [True, False])
def test_skip_deletes_a_stored_sample_and_is_safe_to_repeat(rs, client, known) -> None:
    module, _path = rs
    sample = _sample(module)  # recorded, model still downloading or transcription never reached
    if not known:
        module._voice["path"] = None
    for _ in range(2):
        assert client.post(DISCARD, headers=JSON_HEADERS, json={}).status_code == 200
        assert not sample.exists() and module._voice["path"] is None


def _refuse_unlink(*_args, **_kwargs):
    raise PermissionError("read-only")


@pytest.mark.parametrize("delete_fails", [False, True])
@pytest.mark.parametrize("running", ["record", "transcribe"])
def test_skip_waits_for_a_running_test_and_confirms_the_delete(rs, client, monkeypatch, running, delete_fails) -> None:
    module, _path = rs
    other = TestClient(module.app, base_url=BASE, client=("127.0.0.1", 50000))
    answers: list[int] = []
    skip = threading.Thread(
        target=lambda: answers.append(other.post(DISCARD, headers=JSON_HEADERS, json={}).status_code)
    )

    def skipped_meanwhile() -> None:
        if delete_fails:
            monkeypatch.setattr(Path, "unlink", _refuse_unlink)
        skip.start()
        deadline = time.monotonic() + 5
        while not module._voice.get("discard") and time.monotonic() < deadline:
            time.sleep(0.01)
        assert module._voice.get("discard") and not answers, "the skip must not answer while the test runs"

    def recorder(sample_path, _loop):
        skipped_meanwhile()
        sample_path.write_bytes(b"RIFF")  # written after the skip arrived
        return {"peak_db": -20.0, "mean_db": -30.0}

    if running == "record":
        monkeypatch.setattr(module, "_record_mic_sample", recorder)
    else:
        _sample(module)
        monkeypatch.setattr(module, "_transcribe_voice_sample", lambda _p: skipped_meanwhile() or "words")
    client.post(f"/api/first-start/voice-test/{running}", headers=JSON_HEADERS, json={})
    skip.join(timeout=15)
    assert answers == [500 if delete_fails else 200]
    assert module._voice_sample_path().exists() is delete_fails


def test_a_recording_that_arrives_after_a_skip_is_removed_by_the_second_skip(rs, client, monkeypatch) -> None:
    module, _path = rs
    monkeypatch.setattr(
        module, "_record_mic_sample", lambda p, _l: p.write_bytes(b"RIFF") and {"peak_db": -20.0, "mean_db": -30.0}
    )
    assert client.post(DISCARD, headers=JSON_HEADERS, json={}).status_code == 200
    client.post("/api/first-start/voice-test/record", headers=JSON_HEADERS, json={})
    assert module._voice_sample_path().exists()
    assert client.post(DISCARD, headers=JSON_HEADERS, json={}).status_code == 200
    assert not module._voice_sample_path().exists()


def test_skip_gives_up_with_an_error_when_the_test_never_ends(rs, client, monkeypatch) -> None:
    module, _path = rs
    sample = _sample(module)
    module._voice["recording"] = True
    monkeypatch.setattr(nt_first_start, "VOICE_DISCARD_WAIT_SECONDS", 0.2)
    assert client.post(DISCARD, headers=JSON_HEADERS, json={}).status_code == 500
    assert sample.exists() and module._voice["discard"] is True


def test_skip_reports_a_sample_it_could_not_delete(rs, client, monkeypatch) -> None:
    module, _path = rs
    sample = _sample(module)
    monkeypatch.setattr(Path, "unlink", _refuse_unlink)
    assert client.post(DISCARD, headers=JSON_HEADERS, json={}).status_code == 500
    assert sample.exists()


def test_skip_has_the_same_guard_as_the_other_voice_routes(rs, client) -> None:
    module, _path = rs
    sample = _sample(module)
    foreign = {**JSON_HEADERS, "origin": "https://evil.example"}
    remote = TestClient(module.app, base_url=BASE, client=("192.0.2.10", 50000))
    for probe, headers in ((client, foreign), (remote, JSON_HEADERS)):
        for route in ("/api/first-start/voice-test/transcribe", DISCARD):
            assert probe.post(route, headers=headers, json={}).status_code == 403
    assert sample.exists()


def test_open_settings_only_accepts_the_fixed_panes(rs, client, monkeypatch) -> None:
    module, _path = rs
    calls: list[list[str]] = []
    monkeypatch.setattr(nt_first_start.sys, "platform", "darwin")
    monkeypatch.setattr(nt_first_start.subprocess, "run", lambda cmd, **kwargs: calls.append(cmd))
    endpoint = "/api/first-start/open-settings"
    assert client.post(endpoint, headers=JSON_HEADERS, json={"pane": "microphone"}).status_code == 200
    assert calls == [["open", "x-apple.systempreferences:com.apple.preference.security?Privacy_Microphone"]]
    for pane in ("../evil", "https://evil.example", "", "microphone; rm -rf /"):
        assert client.post(endpoint, headers=JSON_HEADERS, json={"pane": pane}).status_code == 400
    assert len(calls) == 1


def test_provider_endpoint_uses_the_shared_writer(rs, client, monkeypatch) -> None:
    from oncue.websocket import hub_wizard

    seen: list[tuple[str, str | None]] = []

    async def fake_save(value: str, *, provider: str | None = None):
        seen.append((value, provider))
        return {"ok": True, "status": 200, "reason": "saved", "provider": provider}

    monkeypatch.setattr(hub_wizard, "save_provider_key", fake_save)
    data = client.post(
        "/api/first-start/provider", headers=JSON_HEADERS, json={"provider": "openai", "key": "sk-secret-1234"}
    ).json()
    assert seen == [("sk-secret-1234", "openai")]
    assert data["ok"] is True and data["provider"] == "openai"
    assert data["message"] == "Saved. OnCue uses this AI service for summaries."


# --- catalogues --------------------------------------------------------------


def _catalog(language: str) -> dict:
    return yaml.safe_load((REPO_ROOT / "config" / "i18n" / f"{language}.yaml").read_text(encoding="utf-8"))


def test_first_start_texts_exist_in_both_languages() -> None:
    en, nl = _catalog("en")["first_start"], _catalog("nl")["first_start"]
    assert set(en) == set(nl) and all(en.values()) and all(nl.values())
    assert en["privacy_link"] == "privacy statement" and nl["privacy_link"] == "privacyverklaring"
    assert _catalog("en")["recorder"]["first_start_required"] == "Finish the first-start setup before you record."
    assert (
        _catalog("nl")["recorder"]["first_start_required"] == "Rond eerst de eerste installatie af voordat je opneemt."
    )


def test_start_page_loads_the_wizard_and_offers_the_reopen_link(server_client) -> None:
    page = server_client.get("/").text
    assert "/first-start.js" in page and "/css/first-start.css" in page
    assert 'id="setup-again"' in page


def test_catalog_endpoint_carries_the_first_start_section(server_client) -> None:
    client = server_client
    assert client.get("/i18n/en.json").json()["first_start"]["privacy_title"] == "Welcome to OnCue"
    assert client.get("/first-start.js").status_code == 200
    assert client.get("/css/first-start.css").headers["content-type"].startswith("text/css")


def test_two_first_start_routers_share_no_voice_sample(rs) -> None:
    module, _path = rs
    other_voice = {"recording": False, "path": None, "peak_db": None, "mean_db": None}
    other = nt_first_start.FirstStartDeps(
        **{**module.deps.__dict__, "voice": other_voice, "voice_lock": threading.Lock()}
    )
    with TestClient(FastAPI(), base_url=BASE, client=("127.0.0.1", 50000)) as probe:
        probe.app.include_router(nt_first_start.build_first_start_router(other))
        module._voice.update({"path": "/somewhere/else.wav"})
        assert probe.get("/api/first-start").status_code == 200
    assert other_voice["path"] is None
