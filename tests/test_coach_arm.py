"""Live coach switched on before a recording: arm, attach at the start, clear (plan 1.5, rows 1, 3, 9, 10)."""

from __future__ import annotations

import asyncio

from fastapi import FastAPI
from fastapi.testclient import TestClient

from oncue.server.coach_routes import build_coach_router
from oncue.server.recording import StartResult
from oncue.server.state import coach_status
from tests.test_coach_enable import Policy, _policy, _wire
from tests.test_consent_layer_prompt import Monitor, _prompt_start


def _armed_client(tmp_path, policy=None):
    engine, state, coach, sessions, _w, audit = _wire(tmp_path, policy or _policy())
    state.recording.engine = None  # idle: the layer waits for a recording
    app = FastAPI()
    app.include_router(build_coach_router(coach, state, lambda: 8760))
    return engine, state, coach, audit, sessions, TestClient(app, client=("127.0.0.1", 50000))


def test_on_with_no_recording_arms_and_starts_nothing(tmp_path) -> None:
    _e, state, coach, audit, sessions, client = _armed_client(tmp_path)
    response = client.post("/api/coach/on", json={})
    assert response.status_code == 200 and response.json()["armed"] is True
    assert coach_status(state) == {"on": False, "armed": True, "session": None, "arm_reason": None}
    assert not coach.attached and sessions == [] and audit == [] and state.recording.engine is None


def test_a_refused_arm_leaves_the_state_unchanged(tmp_path) -> None:
    _e, state, _c, audit, _s, client = _armed_client(tmp_path, _policy(model=False))
    refused = client.post("/api/coach/on", json={})
    assert (refused.status_code, refused.json()["detail"]) == (403, "model_downloading")
    assert coach_status(state)["armed"] is False and state.coach.armed_config is None
    assert [r["event_type"] for r in audit] == ["coach_layer_refused"]


def test_a_second_on_while_armed_is_409(tmp_path) -> None:
    _e, state, _c, _a, _s, client = _armed_client(tmp_path)
    assert client.post("/api/coach/on", json={}).status_code == 200
    again = client.post("/api/coach/on", json={})
    assert (again.status_code, again.json()["detail"]) == (409, "already_on")
    assert state.coach.armed is True


def test_a_notes_start_while_armed_attaches_and_clears_the_arm(tmp_path) -> None:
    engine, state, coach, audit, sessions, client = _armed_client(tmp_path)
    client.post("/api/coach/on", json={})
    state.recording.engine = engine  # the recording started

    async def run() -> None:
        await coach.attach_armed(StartResult("started"))
        assert coach.attached
        await coach.detach(off_reason="manual")

    asyncio.run(run())
    assert state.coach.armed is False and state.coach.armed_config is None and state.coach.arm_reason is None
    assert len(sessions) == 1 and audit[0]["event_type"] == "coach_layer_on"


def test_a_failed_attach_check_keeps_the_recording_and_clears_the_arm_with_a_reason(tmp_path) -> None:
    engine, state, coach, audit, sessions, client = _armed_client(tmp_path)
    client.post("/api/coach/on", json={})
    state.recording.engine = engine
    coach._policy = _policy(licence=Policy(False))  # the licence lapsed between the arm and the start
    asyncio.run(coach.attach_armed(StartResult("started")))
    assert state.recording.engine is engine and not coach.attached and sessions == []
    status = coach_status(state)
    assert status == {"on": False, "armed": False, "session": None, "arm_reason": "entitlement_lapsed"}
    assert audit[-1]["event_type"] == "coach_layer_refused"


def test_a_failed_armed_start_clears_the_arm_with_the_reason(tmp_path) -> None:
    _e, state, coach, _a, _s, client = _armed_client(tmp_path)
    client.post("/api/coach/on", json={})
    asyncio.run(coach.attach_armed(StartResult("failed", "no_microphone")))
    assert coach_status(state) == {"on": False, "armed": False, "session": None, "arm_reason": "no_microphone"}


def test_off_while_armed_clears_the_arm(tmp_path) -> None:
    _e, state, coach, _a, _s, client = _armed_client(tmp_path)
    client.post("/api/coach/on", json={})
    assert client.post("/api/coach/off", json={}).json() == {"ok": True, "was_on": True}
    assert state.coach.armed is False and state.coach.armed_config is None
    asyncio.run(coach.attach_armed(StartResult("started")))  # nothing left to attach
    assert not coach.attached


def test_a_prompt_no_clears_the_arm(tmp_path, monkeypatch) -> None:
    from oncue.websocket import hub_api
    from oncue.websocket.hub_auth import require_token

    _e, state, coach, _a, _s, client = _armed_client(tmp_path)
    client.post("/api/coach/on", json={})
    app = FastAPI()
    app.state.disarm = coach.disarm
    app.include_router(hub_api.router)
    app.dependency_overrides[require_token] = lambda: None
    monkeypatch.setattr(hub_api, "get_active_monitor", lambda: type("M", (), {"decline_consent": lambda s, _i: True})())
    answer = TestClient(app).post("/api/autostart/decline", json={"prompt_id": "p1"})
    assert answer.status_code == 200 and state.coach.armed is False


def test_a_prompt_yes_notes_on_an_armed_app_starts_notes_only_and_clears_the_arm(tmp_path) -> None:
    engine, state, coach, audit, sessions, client = _armed_client(tmp_path)
    client.post("/api/coach/on", json={})
    outcome, calls = _prompt_start(coach, state, engine, "notes", Monitor())
    assert (outcome.layer, outcome.reason) == ("notes", None) and len(calls) == 1
    assert state.coach.armed is False and state.coach.armed_config is None
    assert not coach.attached and sessions == [] and audit == []


def test_a_profile_tightened_after_the_arm_refuses_the_attach(tmp_path, monkeypatch) -> None:
    from oncue.core import context_docs
    from tests.test_coach_enable import _real_ceilings

    monkeypatch.setattr(context_docs, "UPLOAD_ROOT", tmp_path / "klanten")
    (tmp_path / "klanten" / "acme-corp").mkdir(parents=True)
    profile = tmp_path / "klanten" / "acme-corp" / "klant.yaml"
    profile.write_text("bedrijf: Acme Corp B.V.\nprivacy: public\n", encoding="utf-8")
    engine, state, coach, audit, sessions, client = _armed_client(tmp_path, _real_ceilings())
    body = {"dossier": {"client_slug": "acme-corp"}, "llm": {"provider": "openai"}}
    assert client.post("/api/coach/on", json=body).status_code == 200
    profile.write_text("bedrijf: Acme Corp B.V.\nprivacy: local\n", encoding="utf-8")
    state.recording.engine = engine
    asyncio.run(coach.attach_armed(StartResult("started")))
    assert state.recording.engine is engine and not coach.attached and sessions == []
    assert coach_status(state)["arm_reason"] == "privacy_ceiling"
    assert audit[-1]["event_type"] == "coach_layer_refused"


def test_a_busy_start_keeps_the_arm_for_the_real_one(tmp_path) -> None:
    engine, state, coach, _a, sessions, client = _armed_client(tmp_path)
    client.post("/api/coach/on", json={})
    asyncio.run(coach.attach_armed(StartResult("busy")))
    assert state.coach.armed is True and state.coach.arm_reason is None and sessions == []
    state.recording.engine = engine
    asyncio.run(coach.attach_armed(StartResult("started")))
    assert len(sessions) == 1 and state.coach.armed is False
