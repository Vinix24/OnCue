"""The recording bar and the dashboard answer one autostart prompt.

Real one-server app, real ``AutostartMonitor`` (scripted microphone reader and clock) and the
real recorder (replayed microphone). The bar is a fake socket on the runtime's client set; its
answers go through ``runtime.handle_consent``, the function the ``/ws`` route calls.
"""

from __future__ import annotations

import asyncio
import json
import time
import wave

import httpx
import pytest

from oncue.audio import recorder_engine
from oncue.audio.replay import ReplayAudioStream
from oncue.core import consent, first_start
from oncue.core.audit_ledger import NDJSONAuditWriter
from oncue.core.autostart_monitor import TRIGGER_VIDEO, set_active_monitor
from oncue.server import layer_policy
from oncue.server.app import create_app
from oncue.server.state import reset_state_for_tests
from oncue.websocket import hub, hub_api, hub_core
from tests.test_autostart_prospect_source import _AllowAllExcept, _armed_monitor


class _Bar:
    def __init__(self) -> None:
        self.messages: list[dict] = []

    async def send_json(self, message: dict) -> None:
        self.messages.append(message)

    def of(self, kind: str) -> list[dict]:
        return [m for m in self.messages if m.get("type") == kind]


class _Surface:
    def __init__(self, app, bar: _Bar, monitor, offset: list[float]) -> None:
        self.app, self.bar, self.monitor, self.offset = app, bar, monitor, offset
        self.runtime = app.state.runtime
        self.prompt_id = monitor.pending_prompt()["prompt_id"]

    async def settle(self) -> None:
        for _ in range(5):
            await asyncio.sleep(0)
    async def bar_answers(self, answer: str, prompt_id: str | None = None) -> None:
        await self.runtime.handle_consent(
            {"action": "consent", "prompt_id": prompt_id or self.prompt_id, "answer": answer}
        )
        await self.settle()

    async def rest(self, route: str, prompt_id: str | None = None) -> int:
        transport = httpx.ASGITransport(app=self.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
            response = await client.post(f"/api/autostart/{route}", json={"prompt_id": prompt_id or self.prompt_id})
        await self.settle()
        return response.status_code

    def expire(self) -> None:
        self.offset[0] += 1000  # the microphone reader reports nothing any more, so the observation goes stale

        def failing_reader(candidates):
            raise OSError("the microphone reader failed")

        self.monitor.detect_fn = failing_reader
        self.monitor.tick()


@pytest.fixture()
async def surface(tmp_path, monkeypatch):
    reset_state_for_tests()
    monkeypatch.setattr(hub_core, "get_feature_policy", lambda: _AllowAllExcept())
    monkeypatch.setenv("ONCUE_DEV_TIER", "pro")
    monkeypatch.setenv("CONSENT_TRACKING_ENABLED", "true")
    monkeypatch.setenv("CONSENT_TIER", "strict")
    monkeypatch.setattr(first_start, "default_path", lambda: tmp_path / "first_start.json")
    first_start.accept_privacy()
    first_start.mark_completed()
    monkeypatch.setattr(consent, "get_audit_writer", lambda: NDJSONAuditWriter(tmp_path / "consent.ndjson"))
    microphone = tmp_path / "microphone.wav"
    with wave.open(str(microphone), "wb") as wav:
        wav.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        wav.writeframes(b"\x00\x20" * 1024)
    monkeypatch.setattr(recorder_engine, "MicStream", lambda config, device: ReplayAudioStream(microphone))

    monkeypatch.setattr(hub_core, "broadcast", lambda channel, payload: asyncio.sleep(0))
    app = create_app()
    app.dependency_overrides[hub_api.require_token] = lambda: None
    runtime = app.state.runtime
    runtime.sessions_dir = tmp_path / "sessions"
    runtime.audiotee_path = str(tmp_path / "missing-audiotee")
    runtime.state.closing = True  # finished recordings stay pending, no transcription worker
    bar = _Bar()
    runtime.state.clients.add(bar)
    monkeypatch.setattr(hub, "_prompt_event_handler", runtime.controller.broadcast)
    offset = [0.0]
    monitor = _armed_monitor(TRIGGER_VIDEO, _AllowAllExcept(), one_server=True)
    monitor.clock = lambda: time.monotonic() + offset[0]
    set_active_monitor(monitor)
    result = _Surface(app, bar, monitor, offset)
    await result.settle()
    yield result
    set_active_monitor(None)
    await runtime.shutdown()
    reset_state_for_tests()


async def test_a_bar_that_connects_during_a_prompt_gets_it_until_it_expires(surface) -> None:
    pending = surface.runtime.state_message()["pending_consent"]
    assert pending == {
        "prompt_id": surface.prompt_id,
        "app": "fake-process",
        "source": TRIGGER_VIDEO,
        "offered_layers": hub_core.offered_layers(),
    }
    surface.expire()
    assert surface.runtime.state_message()["pending_consent"] is None


async def test_the_bar_hears_a_prompt_open(surface) -> None:
    surface.expire()  # the fixture's prompt lapses; the reader works again and a new prompt opens
    surface.monitor.detect_fn = lambda candidates: ("fake-process", 4242, ["fake-process"])
    surface.bar.messages.clear()
    for _ in range(3):
        surface.monitor.tick()
    await surface.settle()
    opened = surface.bar.of("consent_required")
    assert len(opened) == 1 and opened[0]["app"] == "fake-process"
    assert opened[0]["prompt_id"] == surface.monitor.pending_prompt()["prompt_id"] != surface.prompt_id
    assert opened[0]["offered_layers"] == hub_core.offered_layers()


async def test_bar_yes_starts_one_notes_recording_with_the_prompt_id(surface, tmp_path) -> None:
    await surface.bar_answers("yes")
    recording = surface.runtime.state.recording
    assert recording.engine is not None and recording.prompt_id == surface.prompt_id
    records = [json.loads(line) for line in (tmp_path / "consent.ndjson").read_text().splitlines()]
    assert [r["prompt_id"] for r in records] == [surface.prompt_id]
    assert surface.bar.of("consent_failed") == []
    assert [m["outcome"] for m in surface.bar.of("consent_resolved")][-1] == "accepted"


async def test_bar_no_starts_nothing_and_disarms(surface, monkeypatch) -> None:
    disarmed: list[bool] = []
    monkeypatch.setattr(surface.app.state.coach, "disarm", lambda *a: disarmed.append(True))
    await surface.bar_answers("no")
    assert surface.runtime.state.recording.engine is None
    assert disarmed == [True]
    assert surface.bar.of("consent_resolved")[-1]["outcome"] == "declined"


async def test_bar_yes_then_rest_confirm_is_one_recording_and_one_refusal(surface) -> None:
    await surface.bar_answers("yes")
    engine = surface.runtime.state.recording.engine
    assert await surface.rest("confirm") == 409
    assert surface.runtime.state.recording.engine is engine


async def test_rest_confirm_then_bar_yes_is_one_recording_and_one_refusal(surface) -> None:
    assert await surface.rest("confirm") == 200
    engine = surface.runtime.state.recording.engine
    await surface.bar_answers("yes")
    assert surface.runtime.state.recording.engine is engine
    assert [m["reason"] for m in surface.bar.of("consent_failed")] == ["no_pending_prompt"]


async def test_a_stale_id_from_the_bar_is_refused_and_starts_nothing(surface) -> None:
    await surface.bar_answers("yes", prompt_id="an-older-prompt")
    assert surface.runtime.state.recording.engine is None
    failed = surface.bar.of("consent_failed")
    assert failed == [{"type": "consent_failed", "prompt_id": "an-older-prompt", "reason": "no_pending_prompt"}]
    assert surface.monitor.pending_prompt() is not None  # the open prompt is untouched


async def test_a_malformed_bar_answer_is_refused(surface) -> None:
    await surface.runtime.handle_consent({"action": "consent", "prompt_id": surface.prompt_id, "answer": "maybe"})
    await surface.runtime.handle_consent({"action": "consent", "answer": "yes"})
    assert surface.runtime.state.recording.engine is None
    assert [m["reason"] for m in surface.bar.of("consent_failed")] == ["invalid_answer"] * 2


async def test_a_refused_start_tells_the_bar_why(surface, monkeypatch) -> None:
    monkeypatch.setattr(surface.runtime, "start_refusal", lambda: "model_downloading")
    await surface.bar_answers("yes")
    assert surface.runtime.state.recording.engine is None
    assert surface.bar.of("consent_failed")[-1]["reason"] == "model_downloading"


@pytest.mark.parametrize("how", ["confirm", "decline", "expiry"])
async def test_consent_resolved_reaches_the_bar(surface, how) -> None:
    if how == "expiry":
        surface.expire()
        await surface.settle()
    else:
        assert await surface.rest(how) == 200
    resolved = surface.bar.of("consent_resolved")
    assert [(m["prompt_id"], m["outcome"]) for m in resolved] == [
        (surface.prompt_id, {"confirm": "accepted", "decline": "declined", "expiry": "expired"}[how])
    ]


async def _bar_answers_with_layer(surface, layer: str | None) -> None:
    msg = {"action": "consent", "prompt_id": surface.prompt_id, "answer": "yes"}
    if layer is not None:
        msg["layer"] = layer
    await surface.runtime.handle_consent(msg)
    await surface.settle()


async def test_bar_yes_with_the_assistant_layer_starts_it_when_offered(surface, monkeypatch) -> None:
    coach, enabled = surface.app.state.coach, []

    async def enable(call_config, module_configs, **kwargs):
        enabled.append(kwargs["layer"])
        return layer_policy.Ok()

    monkeypatch.setattr(coach._policy, "offered_layers", lambda: ("notes", "notes_plus_assist"))
    monkeypatch.setattr(coach._policy, "check", lambda **kwargs: layer_policy.Ok())
    monkeypatch.setattr(coach, "enable", enable)
    monkeypatch.setattr("oncue.server.coach._apply_klant_config", lambda config: None)
    await _bar_answers_with_layer(surface, "notes_plus_assist")
    assert enabled == ["notes_plus_assist"]
    assert surface.runtime.state.recording.engine is not None
    assert surface.bar.of("consent_failed") == []


def _recording_prompt_yes(surface):
    real = surface.runtime.prompt_yes
    surface.asked = []

    async def ask(prompt_id: str, layer: str):
        surface.asked.append((prompt_id, layer))
        return await real(prompt_id, layer)

    return ask


async def test_bar_yes_with_the_assistant_layer_is_refused_when_not_offered(surface, monkeypatch) -> None:
    monkeypatch.setattr(surface.app.state.coach._policy, "offered_layers", lambda: ("notes",))
    await _bar_answers_with_layer(surface, "notes_plus_assist")
    assert surface.runtime.state.recording.engine is None
    assert [m["reason"] for m in surface.bar.of("consent_failed")] == ["layer_not_offered"]


async def test_bar_yes_without_a_layer_starts_notes(surface, monkeypatch) -> None:
    monkeypatch.setattr(surface.runtime, "prompt_yes", _recording_prompt_yes(surface))
    await _bar_answers_with_layer(surface, None)
    assert surface.asked == [(surface.prompt_id, "notes")]
    assert surface.runtime.state.recording.engine is not None


@pytest.mark.parametrize("layer", ["everything", None, ["notes"]])
async def test_bar_yes_with_an_unknown_layer_is_invalid(surface, layer) -> None:
    await surface.runtime.handle_consent(
        {"action": "consent", "prompt_id": surface.prompt_id, "answer": "yes", "layer": layer}
    )
    assert surface.runtime.state.recording.engine is None
    assert [m["reason"] for m in surface.bar.of("consent_failed")] == ["invalid_answer"]
