"""Real licence decisions through the running microphone monitor and prompt routes."""

from __future__ import annotations

import asyncio
import json
from functools import partial
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from oncue.audio import mic_trigger, mic_usage
from oncue.audio.mic_usage import MicUsageOk, MicUser
from oncue.auth import revocation_cache
from oncue.auth.feature_policy import FeaturePolicy
from oncue.core.autostart_monitor import RuntimeAutostartMonitor
from oncue.server import app as server_app
from oncue.server.layer_policy import ASSIST_LAYER
from oncue.websocket import hub, hub_core
from oncue.wizard.steps import StepResult
from tests.auth._dev_anchor import requires_dev_anchor
from tests.one_server import BASE, GOOD_ORIGIN, build_one_server

USER = MicUser(100, "com.google.Chrome")
VECTOR = json.loads((Path(__file__).parent / "fixtures/license_pro_test_vector.json").read_text())


@pytest.fixture
def running(monkeypatch, tmp_path, authed_client):
    microphone = {"now": 0.0, "users": ()}
    prompts = []

    async def broadcast(channel, payload):
        if channel == "system" and payload["type"] == "autostart_consent_required":
            prompts.append(payload)

    monkeypatch.setattr(revocation_cache, "_CACHE_PATH", tmp_path / "rc.json")
    monkeypatch.setattr(revocation_cache, "_now", lambda: 10_000_000.0)
    monkeypatch.setattr(revocation_cache, "_fetch_revocation", lambda lid, url: {"revoked": False, "expires_at": 0})
    monkeypatch.setattr("sys.platform", "darwin")
    monkeypatch.setattr(mic_usage, "mic_usage_available", lambda: True)
    monkeypatch.setattr(mic_trigger, "MicTrigger", partial(
        mic_trigger.MicTrigger, reader=lambda: MicUsageOk(microphone["users"]), clock=lambda: microphone["now"],
    ))
    monkeypatch.setattr(hub, "RuntimeAutostartMonitor", partial(
        RuntimeAutostartMonitor, clock=lambda: microphone["now"],
        consent_arm_check=lambda: StepResult(ok=True, message="enabled"),
    ))
    monkeypatch.setattr(hub_core, "broadcast", broadcast)
    monkeypatch.setattr(hub_core, "live_coach_installed", lambda: True)
    monkeypatch.setattr(server_app, "LIVE_COACH_INSTALLED", True)
    monkeypatch.setattr("oncue.core.audit_ledger.resolve_app_path", lambda name: tmp_path / "audit" / Path(name).name)
    monkeypatch.setenv("AUTOSTART_POLL_INTERVAL_S", "1")
    monkeypatch.setenv("AUTOSTART_DEBOUNCE_ARM_POLLS", "2")
    monkeypatch.setenv("AUTOSTART_DEBOUNCE_DISARM_POLLS", "2")
    monkeypatch.setenv("NOTETAKER_AUTOSTART", "true")
    server = build_one_server(tmp_path, monkeypatch)
    monkeypatch.setenv("AUTOSTART_MONITOR_ENABLED", "true")
    with TestClient(server.app, base_url=BASE, client=("127.0.0.1", 50000)) as client:
        client.headers.update(authed_client.headers)
        client.headers.update(GOOD_ORIGIN)
        monitor = hub.get_active_monitor()
        assert isinstance(monitor.feature_policy, FeaturePolicy)
        assert hub._autostart_monitor_task is not None and not hub._autostart_monitor_task.done()

        async def observe(users):
            microphone["users"] = users
            for _ in range(2):
                microphone["now"] += 3
                await monitor.prepare_tick()
                monitor.tick()
            await asyncio.sleep(0)

        yield SimpleNamespace(
            client=client, server=server, monitor=monitor, prompts=prompts,
            observe=lambda users: client.portal.call(observe, users),
        )


def _prompt(running):
    before = len(running.prompts)
    running.observe((USER,))
    assert len(running.prompts) == before + 1
    prompt = running.prompts[-1]
    assert running.monitor.pending_prompt()["prompt_id"] == prompt["prompt_id"]
    assert running.server.state.recording.engine is None and not hub_core.call_active()
    return prompt


def _degrade(monkeypatch):
    # Same beyond-grace evidence as test_unavailable_beyond_grace_degrades_to_free.
    monkeypatch.setenv("SCP_REVOCATION_GRACE_S", "60")
    monkeypatch.setattr(revocation_cache, "_fetch_revocation", lambda lid, url: None)
    cache = revocation_cache._CACHE_PATH
    temporary = cache.with_suffix(".json.tmp")
    temporary.write_text(json.dumps({
        "abc": {"revoked": False, "expires_at": 0, "checked_at": 0.0},
        "_meta": {"last_success_at": 9_999_000.0},
    }))
    temporary.replace(cache)


def test_free_tier_offers_notes_only(running):
    assert running.monitor.feature_policy.current_tier() == "free"
    assert _prompt(running)["offered_layers"] == ["notes"]


def test_free_tier_still_requires_the_consent_arm_gate(running):
    running.monitor.consent_arm_check = lambda: StepResult(ok=False, message="disabled")
    running.observe((USER,))
    assert running.prompts == [] and running.monitor.pending_prompt() is None
    assert running.server.state.recording.engine is None and not hub_core.call_active()


@requires_dev_anchor
@pytest.mark.parametrize("installed", [True, False])
def test_pro_offers_assistant_only_with_live_coach(running, monkeypatch, installed):
    monkeypatch.setenv("ONCUE_LICENSE", VECTOR["key"])
    monkeypatch.setattr(hub_core, "live_coach_installed", lambda: installed)
    assert running.monitor.feature_policy.current_tier() == "pro"
    assert _prompt(running)["offered_layers"] == (["notes", ASSIST_LAYER] if installed else ["notes"])


@requires_dev_anchor
def test_degrade_beyond_grace_offers_notes_on_the_next_prompt(running, monkeypatch):
    monkeypatch.setenv("ONCUE_LICENSE", VECTOR["key"])
    first = _prompt(running)
    assert first["offered_layers"] == ["notes", ASSIST_LAYER]
    running.observe(())
    assert running.monitor.pending_prompt() is None
    _degrade(monkeypatch)
    second = _prompt(running)
    assert second["prompt_id"] != first["prompt_id"] and second["offered_layers"] == ["notes"]
    assert hub.get_active_monitor() is running.monitor
    assert running.monitor.feature_policy.current_tier() == "free"


@pytest.mark.parametrize("degrade", [False, pytest.param(True, marks=requires_dev_anchor)])
def test_assistant_answer_is_refused_without_entitlement(running, monkeypatch, degrade):
    if degrade:
        monkeypatch.setenv("ONCUE_LICENSE", VECTOR["key"])
    prompt = _prompt(running)
    assert prompt["offered_layers"] == (["notes", ASSIST_LAYER] if degrade else ["notes"])
    if degrade:
        _degrade(monkeypatch)
    response = running.client.post("/api/autostart/confirm", json={
        "prompt_id": prompt["prompt_id"], "layer": ASSIST_LAYER,
    })
    assert (response.status_code, response.json()["detail"]) == (403, "layer_not_offered")
    assert running.server.state.recording.engine is None
    assert not running.server.app.state.coach.attached and not hub_core.call_active()
    assert list(running.server.sessions.iterdir()) == []


def test_free_notes_answer_starts_recording(running):
    prompt = _prompt(running)
    response = running.client.post("/api/autostart/confirm", json={
        "prompt_id": prompt["prompt_id"], "layer": "notes",
    })
    assert response.status_code == 200 and response.json()["layer"] == "notes"
    engine = running.server.state.recording.engine
    assert engine is not None and engine.snapshot().recording and engine.session_dir.is_dir()
    assert running.monitor.pending_prompt() is None
    assert not running.server.app.state.coach.attached and not hub_core.call_active()
