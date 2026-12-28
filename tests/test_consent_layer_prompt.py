"""Recording consent gate and the layer answer of the autostart prompt (plan een-server, P6c2)."""

from __future__ import annotations

import asyncio
import logging

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from oncue.server.app import _enforce_ceilings
from oncue.server.coach import PromptStart
from oncue.server.layer_policy import ASSIST_LAYER
from oncue.server.recording import StartResult
from oncue.websocket import hub_api
from tests.test_coach_enable import Policy, _policy, _wire

PROMPT = {"prompt_id": "p1", "process": "meet", "source": "video"}


class Monitor:
    def __init__(self, prompt: dict[str, str] | None = PROMPT) -> None:
        self.prompt = prompt
        self.confirmed: list[str] = []
        self.expired = 0

    def pending_prompt(self) -> dict[str, str] | None:
        return self.prompt

    def confirm_consent(self, prompt_id: str) -> bool:
        self.confirmed.append(prompt_id)
        return True

    def withdraw_pending(self) -> None:
        self.expired += 1


def _prompt_start(coach, state, engine, layer, monitor, config=None, result=StartResult("started")):
    calls: list[tuple] = []

    async def start(consent, fields) -> StartResult:
        calls.append((consent, fields))
        state.recording.engine = engine if result.ok else None
        return result

    state.recording.engine = None
    cfg = config or {"modules": {}}
    outcome = coach.start_from_prompt(
        monitor, "p1", layer, build_config=lambda _s: dict(cfg), start_refusal=lambda: None, start=start
    )
    return asyncio.run(outcome), calls


class Lapsing(Policy):
    asked = 0

    def allows(self, feature: str) -> bool:
        self.asked += 1
        return self.asked <= 1  # offered when the prompt was shown, lapsed at the answer


PUBLIC = {"modules": {}, "llm": {"provider": "openai", "model": "gpt-4o"}}


@pytest.mark.parametrize(
    ("policy", "config", "reason", "event", "expired"),
    [
        ({"licence": Policy(False)}, None, "layer_not_offered", "consent", False),
        ({"licence": Lapsing()}, None, "entitlement_lapsed", "coach_layer_refused", True),
        ({"ceiling": _enforce_ceilings}, PUBLIC, "privacy_ceiling", "coach_layer_refused", True),
    ],
    ids=["unoffered", "lapsed", "stricter_klant_profile"],
)
def test_a_refused_assistant_answer_starts_nothing(tmp_path, monkeypatch, policy, config, reason, event, expired):
    monkeypatch.setattr("oncue.server.coach._apply_klant_config", lambda c: c.__setitem__("privacy", "local"))
    engine, state, coach, sessions, _w, audit = _wire(tmp_path, _policy(**policy))
    monitor = Monitor()
    outcome, calls = _prompt_start(coach, state, engine, ASSIST_LAYER, monitor, config)
    assert (outcome.layer, outcome.reason) == (None, reason)
    assert calls == [] and state.recording.engine is None and not coach.attached and sessions == []
    assert monitor.confirmed == [] and (monitor.expired >= 1) == expired
    assert [r["event_type"] for r in audit] == [event]
    if reason == "layer_not_offered":
        assert audit[0]["rejected_layer"] == ASSIST_LAYER and audit[0]["consent_given"] is False


def test_notes_starts_no_layer(tmp_path) -> None:
    engine, state, coach, sessions, _w, audit = _wire(tmp_path, _policy())
    outcome, calls = _prompt_start(coach, state, engine, "notes", Monitor())
    assert (outcome.layer, outcome.reason) == ("notes", None)
    assert not coach.attached and sessions == [] and audit == []
    assert calls[0][0] == (True, True) and calls[0][1]["layer"] == "notes"


def test_notes_plus_assist_runs_the_checks_and_attaches(tmp_path) -> None:
    engine, state, coach, _s, _w, audit = _wire(tmp_path, _policy())
    outcome, calls = _prompt_start(coach, state, engine, ASSIST_LAYER, Monitor())
    assert outcome.layer == ASSIST_LAYER and outcome.reason is None and coach.attached
    assert calls[0][1]["offered_layers"] == ("notes", ASSIST_LAYER)
    assert [r["event_type"] for r in audit] == ["coach_layer_on"]


def test_a_prompt_with_another_id_starts_nothing(tmp_path) -> None:
    engine, state, coach, _s, _w, _a = _wire(tmp_path, _policy())
    outcome, calls = _prompt_start(coach, state, engine, "notes", Monitor(prompt=None))
    assert outcome.reason == "no_pending_prompt" and calls == []


def test_offered_layers_follow_the_licence() -> None:
    assert _policy().offered_layers() == ("notes", ASSIST_LAYER)
    assert _policy(licence=Policy(False)).offered_layers() == ("notes",)
    assert _policy(licence=Policy(RuntimeError("x"))).offered_layers() == ("notes",)


def _client(outcome: PromptStart, monkeypatch) -> tuple[TestClient, list]:
    seen: list[tuple] = []

    async def start(_monitor, prompt_id, layer):
        seen.append((prompt_id, layer))
        return outcome

    app = FastAPI()
    app.include_router(hub_api.router)
    app.state.start_from_prompt = start
    app.dependency_overrides[hub_api.require_token] = lambda: None
    monkeypatch.setattr(hub_api, "get_active_monitor", lambda: object())
    monkeypatch.setattr(hub_api, "_mode_alias_logged", False)
    return TestClient(app), seen


def _post(client: TestClient, **body: str) -> int:
    return client.post("/api/autostart/confirm", json={"prompt_id": "p1", **body}).status_code


def test_the_old_mode_field_maps_and_logs_once(monkeypatch, caplog) -> None:
    client, seen = _client(PromptStart(layer="notes"), monkeypatch)
    with caplog.at_level(logging.WARNING):
        assert [_post(client, mode=mode) for mode in ("coach", "notes")] == [200, 200]
    assert seen == [("p1", ASSIST_LAYER), ("p1", "notes")]
    assert sum("'mode' field is deprecated" in r.message for r in caplog.records) == 1
    assert (_post(client, mode="x"), _post(client, layer="x")) == (400, 400)


def test_a_refused_answer_is_not_a_success(monkeypatch) -> None:
    client, _seen = _client(PromptStart(reason="layer_not_offered"), monkeypatch)
    assert _post(client, layer=ASSIST_LAYER) == 403
    client, _seen = _client(PromptStart(reason="no_pending_prompt"), monkeypatch)
    assert _post(client) == 409


def test_the_old_hub_refuses_a_notes_answer_and_starts_nothing(monkeypatch) -> None:
    confirmed: list[str] = []
    monitor = type("M", (), {"confirm_consent": lambda _s, pid: confirmed.append(pid) or True})()
    app = FastAPI()
    app.include_router(hub_api.router)
    app.dependency_overrides[hub_api.require_token] = lambda: None
    monkeypatch.setattr(hub_api, "get_active_monitor", lambda: monitor)
    post = TestClient(app).post
    refused = post("/api/autostart/confirm", json={"prompt_id": "p1", "layer": "notes"})
    assert (refused.status_code, refused.json()["detail"], confirmed) == (403, "layer_not_offered", [])
    assert post("/api/autostart/confirm", json={"prompt_id": "p2", "layer": ASSIST_LAYER}).status_code == 200
    assert confirmed == ["p2"]
