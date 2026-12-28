"""Recording consent gate (plan een-server, P6c2)."""

from __future__ import annotations

import asyncio

import pytest

from oncue.core import consent as consent_mod
from oncue.server.recording import RecordingController, StartResult
from oncue.server.state import AppState
from tests.test_server_state_controller import FakeEngine, _controller


@pytest.fixture
def records(monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    written: list[dict] = []

    class Writer:
        def write(self, record: dict) -> None:
            written.append(record)

    monkeypatch.setattr(consent_mod, "get_audit_writer", lambda: Writer())
    monkeypatch.setattr(consent_mod, "consent_tracking_enabled", lambda: True)
    return written


def _start(controller: RecordingController, tmp_path, consent=None, prompt=None, made: list | None = None):
    def factory(_source: str) -> FakeEngine:
        engine = FakeEngine(tmp_path / "20261125-100000")
        if made is not None:
            made.append(engine)
        return engine

    return asyncio.run(controller.start(factory, consent=consent, prompt=prompt))


def test_strict_without_a_yes_starts_nothing(tmp_path, monkeypatch, records) -> None:
    monkeypatch.setenv("CONSENT_TIER", "strict")
    controller, _ = _controller(AppState())
    made: list[FakeEngine] = []
    for consent in (None, (True, False), (False, False)):
        assert _start(controller, tmp_path, consent, made=made) == StartResult("consent_required")
    assert made == [] and records == []


def test_strict_yes_starts_once_and_records_the_session_id(tmp_path, monkeypatch, records) -> None:
    monkeypatch.setenv("CONSENT_TIER", "strict")
    state = AppState()
    controller, _ = _controller(state)
    made: list[FakeEngine] = []
    assert _start(controller, tmp_path, (True, True), made=made).ok
    assert _start(controller, tmp_path, (True, True), made=made).status == "busy"
    assert len(made) == 1
    assert [(r["session_id"], r["consent_given"]) for r in records] == [("20261125-100000", True)]


def test_prompt_fields_are_additive(tmp_path, monkeypatch, records) -> None:
    monkeypatch.setenv("CONSENT_TIER", "audit")
    controller, _ = _controller(AppState())
    fields = {"prompt_id": "p1", "layer": "notes", "offered_layers": ("notes",)}
    assert _start(controller, tmp_path, (True, True), fields).ok
    assert records[0]["consent_asked"] is True and records[0]["consent_given"] is True
    assert (records[0]["prompt_id"], records[0]["layer"], records[0]["offered_layers"]) == ("p1", "notes", ["notes"])
    assert "rejected_layer" not in records[0]


def test_string_false_is_not_a_yes() -> None:
    from oncue.__main__ import _extract_consent

    assert _extract_consent({"consent": {"asked": "yes", "given": "false"}}) == (False, False)
    assert _extract_consent({"consent_given": "no"}) == (False, False)
    assert _extract_consent({"consent": {"asked": True, "given": True}}) == (True, True)
    assert _extract_consent({"consent_given": True}) == (True, True)


def test_strict_stops_when_the_record_is_not_stored(tmp_path, monkeypatch, records) -> None:
    monkeypatch.setenv("CONSENT_TIER", "strict")
    monkeypatch.setattr(consent_mod, "get_audit_writer", lambda: type("W", (), {"write": lambda s, r: 1 / 0})())
    state = AppState()
    controller, _ = _controller(state)
    made: list[FakeEngine] = []
    result = _start(controller, tmp_path, (True, True), made=made)
    assert result == StartResult("failed", "consent_not_stored")
    assert state.recording.engine is None


def test_strict_unstored_consent_removes_the_folder_and_queues_nothing(tmp_path, monkeypatch, records) -> None:
    monkeypatch.setenv("CONSENT_TIER", "strict")
    monkeypatch.setattr(consent_mod, "get_audit_writer", lambda: type("W", (), {"write": lambda s, r: 1 / 0})())
    state = AppState()
    controller, queue = _controller(state)
    made: list[FakeEngine] = []
    stopped: list[bool] = []
    original_stop = FakeEngine.stop
    monkeypatch.setattr(FakeEngine, "stop", lambda self: stopped.append(True) or original_stop(self))
    assert _start(controller, tmp_path, (True, True), made=made) == StartResult("failed", "consent_not_stored")
    folder = tmp_path / "20261125-100000"
    assert stopped == [True]
    assert not folder.exists()
    assert not (tmp_path / ".trash").exists()
    assert queue.pending == 0
    assert state.recording.engine is None and not state.recording.starting
