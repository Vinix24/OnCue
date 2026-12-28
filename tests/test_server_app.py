"""The one app: both route sets, one lifespan, one process, behind ``python -m oncue.server``."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import threading
from pathlib import Path
from urllib.parse import urljoin

import httpx
import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from oncue.audio.recorder_engine import EngineSnapshot
from oncue.core import first_start
from oncue.core.audit_ledger import NDJSONAuditWriter
from oncue.core.autostart_monitor import STATE_ARMED, STATE_CONSENT_PENDING, STATE_IDLE, AutostartMonitorConfig
from oncue.core.recording_library import RECORDING_MARKER
from oncue.notetaker import api as nt_api
from oncue.notetaker import first_start_api as nt_first_start
from oncue.notetaker import recovery
from oncue.notetaker.sessions import write_marker
from oncue.server import first_start_deps, lifecycle, main
from oncue.server.app import create_app
from oncue.server.recording import StartResult
from oncue.server.state import get_state, reset_state_for_tests
from oncue.websocket import hub, hub_api, hub_core
from oncue.wizard import detectors

BASE = "http://127.0.0.1:8760"
HOST = {"host": "127.0.0.1:8760"}  # the test client sends websockets with its own Host


class FakeEngine:
    markers: list[int] = []

    def __init__(self, directory: Path | None = None, stop_error: Exception | None = None) -> None:
        self.directory = directory
        self.stop_error = stop_error
        self.stops = 0

    def start(self) -> None:
        return None

    def snapshot(self) -> EngineSnapshot:
        return EngineSnapshot(recording=True, elapsed_s=1.0, directory=str(self.directory), streams=[])

    def stop(self) -> Path | None:
        self.stops += 1
        if self.stop_error is not None:
            raise self.stop_error
        return self.directory


class Counters:
    def __init__(self) -> None:
        self.heartbeat_starts = 0
        self.heartbeat_stops = 0
        self.recoveries = 0


@pytest.fixture(autouse=True)
def _app_support_in_tmp(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """serve() takes the lock and reads the old run files under the app-support root: never the checkout's."""
    monkeypatch.setattr("oncue.server.instance_lock.resolve_app_support", lambda: tmp_path)
    monkeypatch.setattr("oncue.server.legacy_guard.resolve_app_support", lambda: tmp_path)


@pytest.fixture()
def counters(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Counters:
    reset_state_for_tests()
    seen = Counters()

    class Heartbeat:
        def stop(self) -> None:
            seen.heartbeat_stops += 1

    def start_heartbeat() -> Heartbeat:
        seen.heartbeat_starts += 1
        return Heartbeat()

    def recover(base, enqueue, loop) -> None:
        seen.recoveries += 1

    monkeypatch.setattr(hub, "start_pro_license_heartbeat", start_heartbeat)
    monkeypatch.setattr(recovery, "recover_sessions", recover)
    monkeypatch.setenv("AUTOSTART_MONITOR_ENABLED", "false")
    yield seen
    reset_state_for_tests()


def _client(tmp_path: Path, host: str = "127.0.0.1") -> TestClient:
    app = create_app()
    app.state.runtime.sessions_dir = tmp_path
    return TestClient(app, base_url=BASE, client=(host, 50000))


def test_route_map_puts_the_recorder_socket_before_the_channel_socket(counters: Counters, tmp_path: Path) -> None:
    app = create_app()
    paths = [getattr(route, "path", None) for route in app.routes]
    assert paths.index("/ws") < paths.index("/ws/{channel}")
    with _client(tmp_path) as client:
        with client.websocket_connect("/ws", headers=HOST) as ws:
            assert ws.receive_json()["type"] == "state"  # the recorder socket accepts without a token
        with pytest.raises(WebSocketDisconnect) as closed:
            with client.websocket_connect("/ws/transcript", headers=HOST):
                pass  # a hub channel refuses a client with neither a token nor a browser origin
        assert closed.value.code == 1008


def test_status_and_api_status_are_two_different_answers(counters: Counters, tmp_path: Path) -> None:
    with _client(tmp_path) as client:
        assert client.get("/status").json()["phase"] == "idle"
        assert "state" in client.get("/api/status").json()


def test_consent_page_loads_every_asset_and_its_catalogs(counters: Counters, tmp_path: Path) -> None:
    client = _client(tmp_path)
    response = client.get("/consent")  # follows the redirect, as the app's web view does
    assert response.status_code == 200 and 'role="alertdialog"' in response.text
    assert "<base" not in response.text and "base-uri 'none'" in response.headers["content-security-policy"]
    url = str(response.url)
    for asset in re.findall(r'(?:src|href)="([^"]+)"', response.text):
        assert client.get(urljoin(url, asset)).status_code == 200, asset
    script = client.get(urljoin(url, "js/autostart-consent.js")).text
    keys = set(re.findall(r'["\']autostart\.(\w+)["\']', response.text + script))
    assert keys
    for language in ("en", "nl", "de", "fr", "es"):
        catalog = client.get(urljoin(url, f"i18n/{language}.json")).json()["autostart"]
        assert [k for k in sorted(keys) if not str(catalog.get(k) or "").strip()] == [], language


def test_config_is_the_union_and_the_switch_endpoints_are_gone(counters: Counters, tmp_path: Path) -> None:
    with _client(tmp_path) as client:
        config = client.get("/api/config").json()
        assert {"ws_port", "consent_tier", "language"} <= set(config)
        assert config["can_switch_route"] is False
        assert client.post("/api/switch-to-transcription").status_code == 404
        assert client.post("/api/switch-to-dashboard").status_code == 404


def test_config_names_the_port_this_app_listens_on(counters: Counters, tmp_path: Path) -> None:
    app = create_app(port=8791)
    app.state.runtime.sessions_dir = tmp_path
    with TestClient(app, base_url="http://127.0.0.1:8791", client=("127.0.0.1", 50000)) as client:
        assert client.get("/api/config").json()["ws_port"] == 8791  # not WS_HUB_PORT's 8760


def test_the_engine_the_one_server_builds_carries_a_bus_the_coach_attaches_to(
    counters: Counters, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(first_start, "default_path", lambda: tmp_path / "first_start.json")
    first_start.accept_privacy()
    first_start.mark_completed()
    runtime = create_app().state.runtime
    runtime.sessions_dir = tmp_path
    built: list = []

    async def start(factory, **kwargs):
        built.append(factory("audiotee"))

    monkeypatch.setattr(runtime.controller, "start", start)
    asyncio.run(runtime.start_recording(None))
    assert built[0].bus is not None
    runtime.state.recording.engine = built[0]
    audio = runtime.controller.attach_live("transcriber")  # raised NoLiveRecordingError without a bus
    assert audio.consumer == "transcriber"
    audio.close()


def test_the_lifespan_starts_the_bar_and_stops_it_after_the_recording(counters: Counters, tmp_path: Path) -> None:
    calls: list[str] = []

    class Bar:
        def start(self) -> None:
            calls.append("start")

        def stop(self) -> None:
            calls.append("stop")

    app = create_app(bar=Bar())
    app.state.runtime.sessions_dir = tmp_path
    with TestClient(app, base_url=BASE, client=("127.0.0.1", 50000)):
        assert calls == ["start"]
    assert calls == ["start", "stop"]


@pytest.mark.parametrize(("argv", "opened"), [([], [8792]), (["--login"], [])])
def test_python_m_oncue_serves_one_port_and_opens_the_page_unless_login(
    counters: Counters, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, argv: list[str], opened: list[int]
) -> None:
    import sys

    import uvicorn

    import oncue.__main__ as app_main

    monkeypatch.setattr(main, "configure_logging", lambda file_name: tmp_path / file_name)
    monkeypatch.setattr(app_main, "ensure_app_support_tree", lambda: None)
    monkeypatch.setattr(app_main, "seed_app_support_defaults", lambda: None)
    seen: list[int] = []
    monkeypatch.setattr(app_main, "open_front_door", seen.append)
    runs: list[dict] = []
    monkeypatch.setattr(uvicorn, "run", lambda app, **kwargs: runs.append({"app": app, **kwargs}))
    monkeypatch.setattr(sys, "argv", ["oncue", "--port", "8792", *argv])
    with pytest.raises(SystemExit) as exited:
        app_main.main()
    assert exited.value.code == 0
    assert [run["port"] for run in runs] == [8792]  # one uvicorn, one port: no hub thread next to it
    for thread in threading.enumerate():
        if thread.name == "front-door-open":
            thread.join(timeout=5)
    assert seen == opened


def test_i18n_serves_only_the_whitelisted_sections(counters: Counters, tmp_path: Path) -> None:
    with _client(tmp_path) as client:
        assert set(client.get("/i18n/en.json").json()) == set(nt_api.I18N_SECTIONS)
        assert client.get("/i18n/ja.json").status_code == 404
        assert client.get("/i18n/..%2Fsecret.json").status_code == 404


def test_one_lifespan_recovers_once(counters: Counters, tmp_path: Path) -> None:
    with _client(tmp_path):
        assert (counters.recoveries, counters.heartbeat_starts, counters.heartbeat_stops) == (1, 1, 0)
    assert (counters.recoveries, counters.heartbeat_starts, counters.heartbeat_stops) == (1, 1, 1)


def test_two_starts_in_one_process_start_one_recording(
    counters: Counters, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    engines: list[FakeEngine] = []

    def make_engine(**kwargs) -> FakeEngine:
        engines.append(FakeEngine(tmp_path))
        return engines[-1]

    monkeypatch.setattr(lifecycle, "RecorderEngine", make_engine)
    monkeypatch.setattr(lifecycle.first_start, "is_complete", lambda state: True)
    runtime = create_app().state.runtime

    async def race() -> None:
        await asyncio.gather(runtime.handle_start({}), runtime.handle_start({}))
        runtime.state.recording.broadcaster.cancel()

    asyncio.run(race())
    assert len(engines) == 1
    assert runtime.state.recording.engine is engines[0]


def test_start_without_finished_setup_starts_nothing(
    counters: Counters, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(lifecycle.first_start, "is_complete", lambda state: False)
    runtime = create_app().state.runtime
    asyncio.run(runtime.handle_start({}))
    assert runtime.state.recording.engine is None


def test_shutdown_finalises_a_running_recording_once(counters: Counters, tmp_path: Path) -> None:
    session = tmp_path / "20261124-100000"
    session.mkdir()
    write_marker(session, RECORDING_MARKER)
    engine = FakeEngine(session)
    app = create_app()
    app.state.runtime.sessions_dir = tmp_path
    get_state().recording.engine = engine
    with TestClient(app, base_url=BASE, client=("127.0.0.1", 50000)):
        pass  # leaving the lifespan is what SIGTERM triggers in uvicorn
    asyncio.run(app.state.runtime.shutdown())  # a second shutdown finds nothing left to finish
    assert engine.stops == 1
    assert get_state().closing is True
    assert not (session / RECORDING_MARKER).exists()
    assert (session / ".transcribe-pending").exists()


def test_a_failing_finalise_is_logged_and_does_not_block_shutdown(
    counters: Counters, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    session = tmp_path / "20261124-110000"
    session.mkdir()
    write_marker(session, RECORDING_MARKER)
    get_state().recording.engine = FakeEngine(session, stop_error=OSError("disk full"))
    app = create_app()
    with caplog.at_level(logging.ERROR, logger="oncue.server"):
        with TestClient(app, base_url=BASE, client=("127.0.0.1", 50000)):
            pass
    assert "could not be finished cleanly" in caplog.text
    assert (session / RECORDING_MARKER).exists()  # the owner marker stays, so recovery picks it up
    assert counters.heartbeat_stops == 1


@pytest.mark.parametrize("path", ["/", "/record", "/bar", "/dashboard/", "/presentation/"])
def test_every_page_family_goes_through_the_security_headers(counters: Counters, tmp_path: Path, path: str) -> None:
    with _client(tmp_path) as client:
        response = client.get(path)
    assert response.status_code == 200
    csp = response.headers["content-security-policy"]
    assert (
        "connect-src 'self' http://localhost:8760 http://127.0.0.1:8760 ws://localhost:8760 ws://127.0.0.1:8760;" in csp
    )
    assert "8780" not in csp
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-frame-options"] == "SAMEORIGIN"


@pytest.mark.parametrize("path", ["/", "/bar", "/i18n/nl.json", "/dashboard/", "/dashboard/js/app.js"])
def test_screens_and_texts_are_checked_again_after_an_update(counters: Counters, tmp_path: Path, path: str) -> None:
    with _client(tmp_path) as client:
        assert client.get(path).headers["cache-control"] == "no-cache"


def test_the_localhost_guard_refuses_a_foreign_client_and_a_foreign_host(counters: Counters, tmp_path: Path) -> None:
    with _client(tmp_path, host="203.0.113.7") as client:
        assert client.get("/api/sessions").status_code == 403
        assert client.get("/silence").status_code == 403
    with _client(tmp_path) as client:
        assert client.get("/api/sessions", headers={"host": "evil.example"}).status_code == 400
        assert client.get("/api/sessions").status_code == 200


def test_the_hub_alone_names_one_origin_in_its_csp() -> None:
    response = TestClient(hub.app).get("/api/status")  # Host "testserver": no host guard on the old app
    assert response.status_code == 200
    assert "8780" not in response.headers["content-security-policy"]


def test_serve_refuses_a_non_local_host_and_passes_the_port(
    counters: Counters, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import uvicorn

    monkeypatch.setattr(main, "configure_logging", lambda file_name: tmp_path / file_name)
    with pytest.raises(ValueError, match="localhost"):
        main.serve(["--host", "0.0.0.0"])
    calls: list[dict] = []
    monkeypatch.setattr(uvicorn, "run", lambda app, **kwargs: calls.append({"app": app, **kwargs}))
    assert main.serve(["--port", "8791"]) == 0
    assert calls[0]["port"] == 8791 and calls[0]["host"] == "127.0.0.1"
    assert hasattr(calls[0]["app"].state, "runtime")


JSON = {"origin": BASE, "content-type": "application/json"}


class Writer:
    def __init__(self) -> None:
        self.events: list[str] = []

    def write(self, record: dict) -> None:
        self.events.append(record["event_type"])


class Downloader:
    def __init__(self, state: str | None) -> None:
        self.state = state

    def status(self) -> dict:
        return {} if self.state is None else {"state": self.state}


def test_the_one_server_serves_the_first_start_wizard(
    counters: Counters, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state_path, writer = tmp_path / "first_start.json", Writer()
    monkeypatch.setattr(first_start, "default_path", lambda: state_path)
    monkeypatch.setattr(first_start_deps, "get_audit_writer", lambda: writer)
    client = _client(tmp_path)
    assert client.get("/api/first-start").json()["complete"] is False
    assert client.post("/api/first-start/privacy", headers=JSON, json={}).json()["privacy_accepted"] is True
    assert client.post("/api/first-start/complete", headers=JSON, json={}).json()["complete"] is True
    assert first_start.is_complete(first_start.read_state(state_path))
    assert writer.events == ["first_start_privacy_accepted", "first_start_completed"]


def test_the_voice_test_records_through_the_injected_microphone(
    counters: Counters, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(first_start, "default_path", lambda: tmp_path / "first_start.json")
    monkeypatch.setattr(
        first_start_deps, "record_mic_sample", lambda path, loop, broadcast: {"peak_db": -20.0, "mean_db": -30.0}
    )
    monkeypatch.setattr(first_start_deps, "tap_probe", lambda: {"status": "ok"})
    data = _client(tmp_path).post("/api/first-start/voice-test/record", headers=JSON, json={}).json()
    assert data == {"status": "recorded", "peak_db": -20.0, "mean_db": -30.0, "tap": "ok"}


@pytest.mark.parametrize(
    ("state", "expected"),
    [
        ("ready", "ready"),
        ("failed", "failed"),
        ("downloading", "downloading"),
        ("missing", "downloading"),
        ("preparing", "downloading"),
        ("weird", "failed"),
        ("", "failed"),
        (None, "failed"),
    ],
)
def test_the_voice_test_model_state_fails_closed_on_an_unknown_state(state: str | None, expected: str) -> None:
    assert first_start_deps.model_state(Downloader(state)) == expected


@pytest.mark.parametrize("state", ["downloading", "missing", "failed", None])
def test_a_start_while_the_model_is_not_ready_starts_nothing(
    counters: Counters, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, state: str | None
) -> None:
    sent: list[dict] = []
    monkeypatch.setattr(lifecycle.first_start, "is_complete", lambda s: True)
    monkeypatch.setattr(lifecycle.nt_i18n, "language", lambda: "en")
    app = create_app(model_downloader=Downloader(state))
    runtime = app.state.runtime
    runtime.sessions_dir = tmp_path / "sessions"

    async def broadcast(message: dict) -> None:
        sent.append(message)

    monkeypatch.setattr(runtime.controller, "broadcast", broadcast)
    asyncio.run(runtime.handle_start({}))
    prompt = asyncio.run(runtime.start_for_prompt((True, True), {"prompt_id": "p1"}))
    assert runtime.state.recording.engine is None
    assert not runtime.sessions_dir.exists()
    assert {"type": "error", "reason": "The speech model is still downloading"} in sent
    assert prompt.status == "failed" and prompt.reason == "model_downloading"


@pytest.fixture()
def prompt_gate(counters, tmp_path, monkeypatch, pro_feature_policy):
    state_path = tmp_path / "first_start.json"
    monkeypatch.setattr(first_start, "default_path", lambda: state_path)
    first_start.accept_privacy(state_path)
    first_start.mark_completed(state_path)
    app = create_app(model_downloader=Downloader("ready"))
    app.state.runtime.sessions_dir = tmp_path / "sessions"
    sent, audit, starts, armed = [], [], [], []
    app.state.coach._audit = audit.append

    async def broadcast(channel, message):
        sent.append(message)

    async def recorder_broadcast(message):
        sent.append(message)

    async def start_engine(mic, *, consent, prompt, ai_choice=None):
        starts.append((consent, prompt))
        return StartResult("started")

    monkeypatch.setattr(hub_core, "broadcast", broadcast)
    monkeypatch.setattr(app.state.runtime.controller, "broadcast", recorder_broadcast)
    monkeypatch.setattr(app.state.runtime, "_start_engine", start_engine)
    for name in ("_AUTOSTART_PLIST_PATH", "_OLD_AUTOSTART_PLIST_PATH"):
        monkeypatch.setattr(detectors, name, tmp_path / "missing.plist")  # as in the app from the .dmg
    monitor = hub._make_autostart_monitor(one_server=True)
    monitor.config = AutostartMonitorConfig(debounce_arm_polls=1)
    monitor.feature_policy = pro_feature_policy
    monitor.clock = lambda: 100.0
    monitor.detect_fn = lambda _c: ("call-process", 1, ["call-process"])
    monitor.telephony_detect_fn = lambda _c: (None, None, [])
    monitor.on_session_arm = armed.append
    monkeypatch.setattr(hub_api, "get_active_monitor", lambda: monitor)
    app.dependency_overrides[hub_api.require_token] = lambda: None
    return app, monitor, sent, audit, starts, armed


@pytest.mark.parametrize(
    ("model_status", "setup", "reason"),
    [
        ({"state": "downloading"}, "complete", "model_downloading"),
        ({"state": "missing"}, "complete", "model_downloading"),
        ({"state": "failed"}, "complete", "model_downloading"),
        ({}, "complete", "model_downloading"),
        ({"state": None}, "complete", "model_downloading"),
        ({"state": []}, "complete", "model_downloading"),
        ({"state": "unknown"}, "complete", "model_downloading"),
        ({"state": "ready"}, "missing", "first_start_required"),
        ({"state": "ready"}, "null", "first_start_required"),
        ({"state": "ready"}, "malformed", "first_start_required"),
        ({"state": "ready"}, "unknown", "first_start_required"),
        ({"state": "ready"}, "unreadable", "first_start_required"),
    ],
)
def test_refused_prompt_expires_without_acceptance_and_the_next_call_can_prompt(
    prompt_gate, tmp_path, monkeypatch, model_status, setup, reason
) -> None:
    app, monitor, sent, audit, starts, armed = prompt_gate
    monkeypatch.setattr(app.state.runtime.model_downloader, "status", lambda: model_status)
    if setup != "complete":
        path = tmp_path / "incomplete.json"
        if setup == "unreadable":
            path.mkdir()  # a failed read must block just like missing or invalid setup evidence
        elif setup != "missing":
            payload = {"null": "null", "malformed": "{", "unknown": '{"completed_at": "unknown"}'}[setup]
            path.write_text(payload, encoding="utf-8")
        monkeypatch.setattr(first_start, "default_path", lambda: path)

    async def run():
        assert monitor.tick() == STATE_CONSENT_PENDING
        prompt_id = monitor.pending_prompt()["prompt_id"]
        # In-process ASGI request: no server, lifespan or audio device is started.
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://127.0.0.1") as client:
            response = await client.post("/api/autostart/confirm", json={"prompt_id": prompt_id, "layer": "notes"})
        await asyncio.sleep(0)  # deliver the monitor's consent_resolved broadcast
        assert (response.status_code, response.json()["detail"]) == (403, reason)
        assert monitor.state == STATE_IDLE and monitor.pending_prompt() is None
        assert [m for m in sent if m["type"] == "consent_resolved"] == [
            {"type": "consent_resolved", "prompt_id": prompt_id, "outcome": "expired"}
        ]
        assert starts == [] and armed == [] and app.state.runtime.state.recording.engine is None
        assert not app.state.runtime.sessions_dir.exists()
        assert len(audit) == 1
        assert (audit[0]["event_type"], audit[0]["session_id"], audit[0]["reason"]) == (
            "coach_layer_refused",
            prompt_id,
            reason,
        )
        await app.state.runtime.handle_start({"consent": {"asked": True, "given": True}})
        message_key = "model_downloading_block" if reason == "model_downloading" else reason
        assert {"type": "error", "reason": lifecycle.nt_i18n.msg(message_key)} in sent
        assert starts == []
        monitor.detect_fn = lambda _c: (None, None, [])
        monitor.tick()
        monitor.detect_fn = lambda _c: ("next-call-process", 2, ["next-call-process"])
        assert monitor.tick() == STATE_CONSENT_PENDING
        assert monitor.pending_prompt()["prompt_id"] != prompt_id
        await asyncio.sleep(0)

    asyncio.run(run())


@pytest.mark.parametrize(("reason", "status"), [("busy", 409), ("model_downloading", 403)])
def test_failed_prompt_start_revokes_acceptance_and_allows_another_prompt(
    prompt_gate, tmp_path, monkeypatch, reason, status
) -> None:
    app, monitor, sent, _audit, _starts, _armed = prompt_gate
    runtime = app.state.runtime
    monkeypatch.delattr(runtime, "_start_engine")  # exercise the real start gate and controller
    runtime.state.recording.starting = reason == "busy"
    if reason == "model_downloading":
        monitor.on_session_arm = lambda _process: setattr(runtime.model_downloader, "state", "downloading")
    audit_path = tmp_path / "audit.ndjson"
    app.state.coach._audit = NDJSONAuditWriter(audit_path).write
    assert runtime.start_refusal() is None

    async def run():
        assert monitor.tick() == STATE_CONSENT_PENDING
        prompt_id = monitor.pending_prompt()["prompt_id"]
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://127.0.0.1") as client:
            response = await client.post("/api/autostart/confirm", json={"prompt_id": prompt_id, "layer": "notes"})
        await asyncio.sleep(0)
        assert (response.status_code, response.json()["detail"]) == (status, reason)
        assert monitor.state == STATE_IDLE and monitor.pending_prompt() is None
        assert [m for m in sent if m["type"] == "consent_resolved"] == [
            {"type": "consent_resolved", "prompt_id": prompt_id, "outcome": "accepted"},
            {"type": "consent_resolved", "prompt_id": prompt_id, "outcome": "expired"},
        ]
        assert runtime.state.recording.engine is None and not runtime.sessions_dir.exists()
        records = [json.loads(line) for line in audit_path.read_text(encoding="utf-8").splitlines()]
        assert len(records) == 1
        assert (records[0]["event_type"], records[0]["session_id"], records[0]["reason"]) == (
            "coach_layer_refused",
            prompt_id,
            reason,
        )
        assert monitor.tick() == STATE_CONSENT_PENDING
        assert monitor.pending_prompt()["prompt_id"] != prompt_id
        await asyncio.sleep(0)

    asyncio.run(run())


def test_ready_downloader_allows_manual_start_and_prompt_yes(prompt_gate) -> None:
    app, monitor, sent, audit, starts, armed = prompt_gate

    async def run():
        await app.state.runtime.handle_start({"consent": {"asked": True, "given": True}})
        assert starts == [((True, True), None)]
        assert monitor.tick() == STATE_CONSENT_PENDING
        prompt_id = monitor.pending_prompt()["prompt_id"]
        outcome = await app.state.start_from_prompt(monitor, prompt_id, "notes")
        await asyncio.sleep(0)
        assert (outcome.layer, outcome.reason) == ("notes", None)
        assert monitor.state == STATE_ARMED and armed == ["call-process"]
        assert len(starts) == 2 and starts[1][0] == (True, True)
        assert starts[1][1]["prompt_id"] == prompt_id and starts[1][1]["layer"] == "notes"
        assert [m for m in sent if m["type"] == "consent_resolved"] == [
            {"type": "consent_resolved", "prompt_id": prompt_id, "outcome": "accepted"}
        ]
        assert audit == []

    asyncio.run(run())


@pytest.mark.parametrize("answer", ["none", "no", "expired", "wrong id"])
def test_no_recording_starts_without_a_yes_on_the_question(prompt_gate, answer) -> None:
    app, monitor, _sent, _audit, starts, armed = prompt_gate

    async def run():
        assert monitor.tick() == STATE_CONSENT_PENDING
        prompt_id = monitor.pending_prompt()["prompt_id"]
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://127.0.0.1") as client:
            if answer == "no":
                assert (await client.post("/api/autostart/decline", json={"prompt_id": prompt_id})).status_code == 200
            elif answer == "expired":
                monitor.withdraw_pending()
            if answer != "none":
                asked = "another-prompt" if answer == "wrong id" else prompt_id
                late = await client.post("/api/autostart/confirm", json={"prompt_id": asked, "layer": "notes"})
                assert late.status_code == 409
        monitor.tick()
        await asyncio.sleep(0)
        assert starts == [] and armed == [] and app.state.runtime.state.recording.engine is None
        assert not app.state.runtime.sessions_dir.exists()

    asyncio.run(run())


def test_the_lifespan_removes_a_voice_sample_left_from_an_earlier_run(
    counters: Counters, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state_path = tmp_path / "state" / "first_start.json"
    monkeypatch.setattr(first_start, "default_path", lambda: state_path)
    sample = nt_first_start.voice_sample_path(state_path)
    sample.parent.mkdir(parents=True)
    sample.write_bytes(b"RIFF")
    app = create_app()
    app.state.runtime.sessions_dir = tmp_path
    with TestClient(app, base_url=BASE, client=("127.0.0.1", 50000)):
        assert not sample.exists()


def test_settings_page_is_served_by_the_one_server_and_loads_settings_js(counters: Counters, tmp_path: Path) -> None:
    with _client(tmp_path) as client:
        response = client.get("/settings")
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/html")
        assert 'src="/js/settings.js"' in response.text and 'href="/css/settings.css"' in response.text
        assert "OnCueSettings.open" in response.text
        assert client.get("/js/settings.js").status_code == 200


def test_silence_page_loads_its_catalog_and_accepts_a_local_answer(counters: Counters) -> None:
    origin = "http://127.0.0.1:8791"
    client = TestClient(create_app(port=8791), base_url=origin, client=("127.0.0.1", 50000))
    response = client.get("/silence")
    assert response.status_code == 200 and response.headers["content-type"].startswith("text/html")
    assert '<main id="question"' in response.text and "<base" not in response.text
    assert "base-uri 'none'" in response.headers["content-security-policy"]
    for asset in re.findall(r'(?:src|href)="([^"]+)"', response.text):
        assert client.get(urljoin(str(response.url), asset)).status_code == 200
    catalog_url = urljoin(str(response.url), "i18n/nl.json")
    assert catalog_url == origin + "/i18n/nl.json"
    catalog = client.get(catalog_url).json()["recorder"]
    keys = re.findall(r'tr\("(silence_\w+)"', response.text)
    assert len(keys) == 5 and all(isinstance(catalog[key], str) and catalog[key] for key in keys)
    assert catalog["silence_question"] == "De opname loopt nog. Doorgaan?"
    answer = client.post("/api/recording/silence-answer", json={"answer": "keep"}, headers={"origin": origin})
    assert answer.status_code == 409 and answer.json()["detail"] == "not_recording"


def test_first_start_page_and_relative_assets(counters: Counters, tmp_path: Path) -> None:
    client = _client(tmp_path)
    response = client.get("/first-start")
    assert response.status_code == 200 and 'data-standalone="true"' in response.text
    assert "<base" not in response.text and "base-uri 'none'" in response.headers["content-security-policy"]
    for asset in re.findall(r'(?:src|href)="([^"]+)"', response.text):
        assert client.get(urljoin(str(response.url), asset)).status_code == 200
    for language in ("en", "nl"):
        assert client.get(urljoin(str(response.url), f"i18n/{language}.json")).json()["first_start"]["privacy_title"]
    assert client.get("/first-start", headers={"origin": "https://example.invalid"}).status_code == 403
    remote = TestClient(client.app, base_url=BASE, client=("192.0.2.1", 50000))
    assert remote.get("/first-start").status_code == 403
