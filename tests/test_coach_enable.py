"""Live coach enable checks and the coach on/off route (plan een-server, P6a2)."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from oncue.server.coach import CoachController
from oncue.server.coach_routes import build_coach_router
from oncue.server.layer_policy import ASSIST_LAYER, LayerPolicy, PromptState, Refused
from tests.test_coach_layer import AUTOSTOP, CONFIG, FakeStream, RecorderEngine, _setup  # noqa: F401


class Policy:
    def __init__(self, allowed: bool | Exception = True) -> None:
        self.allowed = allowed

    def allows(self, _feature: str) -> bool:
        if isinstance(self.allowed, Exception):
            raise self.allowed
        return self.allowed


def _policy(*, setup=True, model=True, licence: Policy | None = None, ceiling=lambda _config: None) -> LayerPolicy:
    return LayerPolicy(
        setup_complete=lambda: setup,
        model_ready=lambda: model,
        feature_policy=lambda: licence or Policy(),
        enforce_ceiling=ceiling,
    )


def _wire(tmp_path, policy: LayerPolicy, *, prospect=None):
    engine, state, recording, coach, sessions, warnings = _setup(tmp_path, prospect=prospect)
    audit: list[dict] = []
    coach._policy = policy
    coach._audit = audit.append
    return engine, state, coach, sessions, warnings, audit


def _enable(coach: CoachController, **kwargs: Any):
    args = {"session_id": "s1", "source": "manual", "layer": ASSIST_LAYER, "config": {}, "prompt": None}
    args.update(kwargs)
    return coach.enable(CONFIG, {}, **args)


def _ceiling_refusal(_config: dict) -> None:
    raise ValueError("provider above the ceiling")


@pytest.mark.parametrize(
    ("policy", "reason"),
    [
        (_policy(setup=False), "setup_incomplete"),
        (_policy(model=False), "model_downloading"),
        (_policy(licence=Policy(False)), "entitlement_lapsed"),
        (_policy(licence=Policy(RuntimeError("no answer"))), "entitlement_lapsed"),
        (_policy(ceiling=_ceiling_refusal), "privacy_ceiling"),
    ],
)
def test_every_refusal_leaves_nothing_behind(tmp_path, policy, reason) -> None:
    engine, state, coach, sessions, _w, audit = _wire(tmp_path, policy)
    result = asyncio.run(_enable(coach))
    assert result == Refused(reason)
    assert not coach.attached and sessions == [] and coach._task is None
    assert not state.coach.call_active
    assert engine.bus._subscribers == [] and state.recording.engine is engine  # recording untouched
    assert engine.auto_stop_enabled
    assert [(r["event_type"], r["reason"]) for r in audit] == [("coach_layer_refused", reason)]


def test_a_licence_lapse_on_a_prompt_start_expires_the_prompt(tmp_path) -> None:
    expired: list[bool] = []
    prompt = PromptState((ASSIST_LAYER,), lambda: expired.append(True))
    _e, _s, coach, sessions, _w, _audit = _wire(tmp_path, _policy(licence=Policy(False)))
    result = asyncio.run(_enable(coach, source="prompt", prompt=prompt))
    assert result == Refused("entitlement_lapsed")
    assert expired == [True] and sessions == [] and not coach.attached


def test_an_unoffered_layer_is_refused_with_rejected_layer(tmp_path) -> None:
    _e, _s, coach, sessions, _w, audit = _wire(tmp_path, _policy())
    prompt = PromptState(("notes",), lambda: None)
    result = asyncio.run(_enable(coach, source="prompt", prompt=prompt))
    assert result == Refused("layer_not_offered")
    assert audit[0]["rejected_layer"] == ASSIST_LAYER and sessions == []
    assert asyncio.run(_enable(coach, source="prompt", prompt=None)) == Refused("layer_not_offered")


def test_a_missing_prospect_stream_warns_and_the_layer_runs(tmp_path) -> None:
    _e, state, coach, sessions, warnings, audit = _wire(tmp_path, _policy(), prospect=FakeStream([], fail_start=True))

    async def run() -> None:
        result = await _enable(coach, config={"privacy": "local"})
        assert result.ok and "prospect" in result.missing
        assert coach.attached
        await coach.detach(off_reason="manual")

    asyncio.run(run())
    assert [w["type"] for w in warnings] == ["audio_warning"]
    on = audit[0]
    assert on["event_type"] == "coach_layer_on" and on["session_id"] == "s1"
    assert on["layer"] == ASSIST_LAYER and on["privacy_profile"] == "local"
    assert {"provider", "features"} <= on.keys() and "coaching.live" in on["features"]
    assert not state.coach.call_active


def test_two_concurrent_enables_produce_one_layer(tmp_path) -> None:
    _e, _s, coach, sessions, _w, audit = _wire(tmp_path, _policy())

    async def run() -> list:
        results = await asyncio.gather(_enable(coach), _enable(coach))
        await coach.detach(off_reason="manual")
        return results

    results = asyncio.run(run())
    assert sorted(type(r).__name__ for r in results) == ["AttachResult", "Refused"]
    assert len(sessions) == 1
    assert [r["event_type"] for r in audit] == ["coach_layer_on", "coach_layer_refused", "coach_layer_off"]


def test_a_failed_audit_write_leaves_no_layer(tmp_path) -> None:
    engine, state, coach, sessions, _w, _audit = _wire(tmp_path, _policy())

    def broken(_record: dict) -> None:
        raise OSError("disk full")

    coach._audit = broken

    async def run() -> None:
        with pytest.raises(OSError):
            await _enable(coach)
        assert not coach.attached

    asyncio.run(run())
    assert engine.bus._subscribers == [] and not state.coach.call_active


def test_a_failed_attach_keeps_auto_stop_off_after_an_earlier_detach(tmp_path) -> None:
    engine, _s, coach, _sessions, _w, _audit = _wire(tmp_path, _policy(), prospect=FakeStream([], fail_start=True))

    async def run() -> None:
        assert (await _enable(coach)).ok
        assert await coach.detach(off_reason="manual")
        assert not engine.auto_stop_enabled
        coach._publish_coaching = _fail
        with pytest.raises(RuntimeError):
            await coach.attach(CONFIG, {})

    async def _fail(_payload: dict) -> None:
        raise RuntimeError("publish failed")

    asyncio.run(run())
    assert not engine.auto_stop_enabled


def test_routes_enforce_the_guard_and_the_checks(tmp_path) -> None:
    _e, state, coach, _sessions, _w, audit = _wire(tmp_path, _policy(model=False))
    app = FastAPI()
    app.include_router(build_coach_router(coach, state, lambda: 8760))
    client = TestClient(app, client=("127.0.0.1", 50000))
    assert client.post("/api/coach/on", json={}, headers={"origin": "http://evil.example"}).status_code == 403
    assert audit == []
    refused = client.post("/api/coach/on", json={})
    assert (refused.status_code, refused.json()["detail"]) == (403, "model_downloading")
    assert client.post("/api/coach/off", json={}).json() == {"ok": True, "was_on": False}
    state.recording.engine = None
    assert (
        client.post("/api/coach/on", json={}).status_code == 403
    )  # no recording: refused by the checks, armed otherwise


def _client(tmp_path, policy: LayerPolicy):
    engine, state, coach, sessions, _w, audit = _wire(tmp_path, policy)
    app = FastAPI()
    app.include_router(build_coach_router(coach, state, lambda: 8760))
    return engine, state, coach, audit, TestClient(app, client=("127.0.0.1", 50000))


def _real_ceilings():
    from oncue.server.app import _enforce_ceilings

    return _policy(ceiling=_enforce_ceilings)


def test_the_transcription_ceiling_refuses_a_cloud_transcriber(tmp_path) -> None:
    _e, _s, _c, audit, client = _client(tmp_path, _real_ceilings())
    body = {"privacy": "local", "transcript": {"backend": "groq"}}
    refused = client.post("/api/coach/on", json=body)
    assert (refused.status_code, refused.json()["detail"]) == (403, "privacy_ceiling")
    assert [r["event_type"] for r in audit] == ["coach_layer_refused"]


def test_the_client_klant_yaml_ceiling_is_applied(tmp_path, monkeypatch) -> None:
    from oncue.core import context_docs

    monkeypatch.setattr(context_docs, "UPLOAD_ROOT", tmp_path / "klanten")
    (tmp_path / "klanten" / "acme-corp").mkdir(parents=True)
    (tmp_path / "klanten" / "acme-corp" / "klant.yaml").write_text(
        "bedrijf: Acme Corp B.V.\nprivacy: local\n", encoding="utf-8"
    )
    _e, _s, _c, audit, client = _client(tmp_path, _real_ceilings())
    body = {"dossier": {"client_slug": "acme-corp"}, "llm": {"provider": "openai"}}
    refused = client.post("/api/coach/on", json=body)
    assert (refused.status_code, refused.json()["detail"]) == (403, "privacy_ceiling")
    assert [r["event_type"] for r in audit] == ["coach_layer_refused"]


def test_the_klant_yaml_privacy_reaches_the_on_record(tmp_path, monkeypatch) -> None:
    from oncue.core import context_docs

    monkeypatch.setattr(context_docs, "UPLOAD_ROOT", tmp_path / "klanten")
    (tmp_path / "klanten" / "acme-corp").mkdir(parents=True)
    (tmp_path / "klanten" / "acme-corp" / "klant.yaml").write_text(
        "bedrijf: Acme Corp B.V.\nprivacy: local\n", encoding="utf-8"
    )
    _e, _s, coach, audit, client = _client(tmp_path, _policy())
    with client:  # one event loop for the request and the layer task it starts
        assert client.post("/api/coach/on", json={"dossier": {"client_slug": "acme-corp"}}).status_code == 200
        assert audit[0]["event_type"] == "coach_layer_on" and audit[0]["privacy_profile"] == "local"
        assert client.post("/api/coach/off", json={}).json()["was_on"] is True


def test_a_failing_audit_writer_leaves_the_auto_stop_as_it_was(tmp_path) -> None:
    engine, _s, coach, _sessions, _w, _audit = _wire(tmp_path, _policy())

    def broken(_record: dict) -> None:
        raise OSError("disk full")

    coach._audit = broken

    async def run() -> None:
        with pytest.raises(OSError):
            await _enable(coach)

    asyncio.run(run())
    assert engine.auto_stop_enabled and engine.bus._subscribers == []
    engine.set_auto_stop_enabled(False)
    asyncio.run(run())
    assert not engine.auto_stop_enabled


def test_off_writes_a_decision_line_before_detaching(tmp_path) -> None:
    engine, _s, coach, audit, client = _client(tmp_path, _policy())
    with client:
        assert client.post("/api/coach/off", json={}).json()["was_on"] is False
        assert audit == []
        assert client.post("/api/coach/on", json={}).status_code == 200
        assert client.post("/api/coach/off", json={}).json() == {"ok": True, "was_on": True}
    off = audit[-1]
    assert off["event_type"] == "coach_layer_off" and off["reason"] == "manual"
    assert off["session_id"] == Path(engine.snapshot().directory).name and not coach.attached


def test_a_recording_swapped_during_the_request_is_refused(tmp_path) -> None:
    engine, state, coach, audit, client = _client(tmp_path, _policy())
    (tmp_path / "b").mkdir()
    other = _setup(tmp_path / "b")[0]  # a second, real recording
    original = coach._policy.check

    def swap(**kwargs):
        state.recording.engine = other  # the recording changes after the route read its session
        return original(**kwargs)

    coach._policy.check = swap
    refused = client.post("/api/coach/on", json={})
    assert (refused.status_code, refused.json()["detail"]) == (409, "no_recording")
    assert not coach.attached and engine.bus._subscribers == []
    assert [r["event_type"] for r in audit] == ["coach_layer_on", "coach_layer_failed"]
    assert audit[1]["reason"] == "no_recording" and not engine.bus._subscribers


def test_a_failing_prompt_expiry_still_records_the_refusal(tmp_path) -> None:
    def boom() -> None:
        raise RuntimeError("expire failed")

    prompt = PromptState((ASSIST_LAYER,), boom)
    _e, _s, coach, _sessions, _w, audit = _wire(tmp_path, _policy(licence=Policy(False)))
    result = asyncio.run(_enable(coach, source="prompt", prompt=prompt))
    assert result == Refused("entitlement_lapsed")
    assert [(r["event_type"], r["reason"]) for r in audit] == [("coach_layer_refused", "entitlement_lapsed")]


def test_a_failing_audit_writer_still_switches_the_layer_off(tmp_path) -> None:
    _e, state, coach, audit, client = _client(tmp_path, _policy())
    with client:
        assert client.post("/api/coach/on", json={}).status_code == 200

        def broken(_record: dict) -> None:
            raise OSError("disk full")

        coach._audit = broken
        off = client.post("/api/coach/off", json={})
    assert off.status_code == 200 and off.json() == {"ok": True, "was_on": True}
    assert not coach.attached and not state.coach.call_active


def test_concurrent_offs_write_one_line_and_name_the_layer_session(tmp_path) -> None:
    engine, state, coach, _sessions, _w, audit = _wire(tmp_path, _policy())

    async def run() -> list[bool]:
        assert (await _enable(coach, session_id="layer-session")).ok
        state.recording.engine = None  # the recording is gone; the layer's own session still counts
        return await asyncio.gather(coach.detach(off_reason="manual"), coach.detach(off_reason="manual"))

    assert sorted(asyncio.run(run())) == [False, True]
    offs = [r for r in audit if r["event_type"] == "coach_layer_off"]
    assert len(offs) == 1 and offs[0]["session_id"] == "layer-session"


def test_off_when_not_on_writes_nothing(tmp_path) -> None:
    _e, _s, coach, _sessions, _w, audit = _wire(tmp_path, _policy())
    assert not asyncio.run(coach.detach(off_reason="manual"))
    assert audit == []


def test_the_on_record_comes_before_the_attach_and_the_warning(tmp_path) -> None:
    _e, _s, coach, _sessions, warnings, audit = _wire(tmp_path, _policy(), prospect=FakeStream([], fail_start=True))
    seen: list[str] = []
    coach._audit = lambda record: seen.append(record["event_type"])

    async def publish(payload: dict) -> None:
        seen.append(payload["type"])

    coach._publish_coaching = publish

    async def run() -> None:
        assert (await _enable(coach)).ok
        await coach.detach(off_reason="manual")

    asyncio.run(run())
    assert seen == ["coach_layer_on", "audio_warning", "coach_layer_off"]


def test_a_failed_attach_after_the_decision_writes_coach_layer_failed(tmp_path) -> None:
    engine, state, coach, sessions, _w, audit = _wire(tmp_path, _policy(), prospect=FakeStream([], fail_start=True))

    async def fail(_payload: dict) -> None:
        raise RuntimeError("publish failed")

    coach._publish_coaching = fail

    async def run() -> None:
        with pytest.raises(RuntimeError):
            await _enable(coach)

    asyncio.run(run())
    assert [r["event_type"] for r in audit] == ["coach_layer_on", "coach_layer_failed"]
    assert not coach.attached and sessions == [] and engine.bus._subscribers == []
    assert engine.auto_stop_enabled and not state.coach.call_active
