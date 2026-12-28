"""The AI service choice stored at the start of a recording and followed by its report (ADR-013, P2d1b)."""

from __future__ import annotations

import asyncio
import json
import logging
import os
from pathlib import Path
from typing import Any

import pytest

from oncue.core import ai_services as reg
from oncue.core import ai_services_sync as sync
from oncue.core import llm_routing
from oncue.core import recording_ai_choice as choice_mod
from oncue.core.config import DetectorConfig
from oncue.modules.reports import __main__ as reports_main
from oncue.modules.reports import generator
from oncue.modules.reports.enrichment import ReportEnrichment, enrich_report
from oncue.server.state import reset_state_for_tests
from tests.one_server import SESSION_ID, build_one_server

LOOP = "http://127.0.0.1:9/v1"
NONE = {"explicit": True, "id": None, "tier": None}


@pytest.fixture
def one_server(tmp_path, monkeypatch):
    yield build_one_server(tmp_path, monkeypatch)
    reset_state_for_tests()


@pytest.fixture(autouse=True)
def register(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / ".env").write_text("", encoding="utf-8")
    monkeypatch.setattr("oncue.core.env_writer._default_env_path", lambda: tmp_path / ".env")
    monkeypatch.setattr(reg, "_path", lambda: tmp_path / "ai_services.json")
    monkeypatch.setattr(llm_routing, "_register_cache", None)
    monkeypatch.delenv("REPORT_LLM_PROVIDER", raising=False)


def make(kind: str, fields: dict[str, str]) -> str:
    return reg.add_service(kind, kind, {"model": "m1", **fields})


def start(rs: Any, msg: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    sent: list[dict[str, Any]] = []

    async def capture(message: dict) -> None:
        sent.append(message)

    monkeypatch.setattr(rs.runtime.controller, "broadcast", capture)
    asyncio.run(rs.runtime.handle_start({"consent": {"asked": True, "given": True}, **msg}))
    return sent


def stored(rs: Any) -> dict[str, Any]:
    return json.loads((rs.sessions / SESSION_ID / choice_mod.FILE_NAME).read_text())


@pytest.mark.parametrize(
    ("field", "expected"),
    [(None, {"explicit": False}), ("null", NONE), ("id", {"explicit": True, "id": "<id>", "tier": "local"})],
)
def test_the_start_stores_the_choice_it_carries(one_server, monkeypatch, field, expected) -> None:
    msg: dict[str, Any] = {"ai_service": None} if field == "null" else {}
    if field == "id":
        msg["ai_service"] = expected["id"] = make("ollama", {"base_url": LOOP})
    start(one_server, msg, monkeypatch)
    assert stored(one_server) == expected
    assert (one_server.sessions / SESSION_ID / choice_mod.FILE_NAME).stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize("value", ["no-such-id", "", 5, ["x"], {"id": "x"}, True, "unreadable-register"])
def test_an_unknown_or_malformed_value_refuses_and_nothing_runs(one_server, tmp_path, monkeypatch, value) -> None:
    if value == "unreadable-register":
        (tmp_path / "ai_services.json").write_text("{not json", encoding="utf-8")
    sent = start(one_server, {"ai_service": value}, monkeypatch)
    assert sent[0]["type"] == "error" and one_server.state.recording.engine is None
    assert not (one_server.sessions / SESSION_ID).exists()


def test_the_autostart_prompt_path_stores_not_explicit(one_server) -> None:
    assert asyncio.run(one_server.runtime.start_for_prompt((True, True), {"prompt_id": "p1"})).ok
    assert stored(one_server) == {"explicit": False}


def test_a_failed_write_refuses_the_start_and_stops_the_recording(one_server, monkeypatch, caplog) -> None:
    def broken(_dir: Path, _choice: dict) -> None:
        raise choice_mod.AIChoiceError("cannot be stored")

    monkeypatch.setattr("oncue.server.recording.write_choice", broken)
    caplog.set_level(logging.INFO)
    assert any(m["type"] == "error" for m in start(one_server, {}, monkeypatch))
    assert one_server.state.recording.engine is None and "AIChoiceError" in caplog.text


def test_a_failed_write_discards_the_recording_instead_of_finalising_it(one_server, monkeypatch, clients) -> None:
    """The folder leaves the library, nothing is queued, and no summary can run on the default service."""
    from oncue.core import recording_library as library
    from oncue.core import recording_summaries as summaries
    from oncue.core.recording_trash import trashed_ids

    def broken(_dir: Path, _choice: dict) -> None:
        raise choice_mod.AIChoiceError("cannot be stored")

    monkeypatch.setattr("oncue.server.recording.write_choice", broken)
    make("openrouter", {})  # a default service exists, so a summary would have somewhere to go
    sent = start(one_server, {"ai_service": None}, monkeypatch)
    session = one_server.sessions / SESSION_ID
    assert any(m["type"] == "error" for m in sent) and not any(m["type"] == "stopped" for m in sent)
    assert one_server.state.recording.engine is None
    assert not session.exists() and library.resolve_session_dir(SESSION_ID, one_server.sessions) is None
    assert SESSION_ID in trashed_ids(one_server.sessions)
    assert one_server.state.transcription.jobs.unfinished_tasks == 0
    assert not (one_server.sessions / ".trash" / SESSION_ID / library.PENDING_MARKER).exists()
    with pytest.raises(summaries.SummaryError):
        summaries.generate_summary(session, "short", detector_config=_config())
    assert clients == []


def test_a_failed_write_removes_the_folder_when_the_trash_refuses(one_server, monkeypatch) -> None:
    def broken(_dir: Path, _choice: dict) -> None:
        raise choice_mod.AIChoiceError("cannot be stored")

    def refused(*_args: Any) -> None:
        raise OSError("trash unavailable")

    monkeypatch.setattr("oncue.server.recording.write_choice", broken)
    monkeypatch.setattr("oncue.server.recording.move_to_trash", refused)
    start(one_server, {}, monkeypatch)
    assert not (one_server.sessions / SESSION_ID).exists()
    assert one_server.state.recording.engine is None and one_server.state.transcription.jobs.unfinished_tasks == 0


def test_a_symlink_in_place_of_the_file_is_not_followed(tmp_path) -> None:
    os.symlink(tmp_path / "victim.json", tmp_path / choice_mod.FILE_NAME)
    with pytest.raises(choice_mod.AIChoiceError):
        choice_mod.write_choice(tmp_path, {"explicit": False})
    assert not (tmp_path / "victim.json").exists()


def test_changing_the_default_during_the_recording_keeps_the_stored_choice(one_server, monkeypatch) -> None:
    first = make("ollama", {"base_url": LOOP})
    start(one_server, {"ai_service": first}, monkeypatch)
    sync.set_default(make("openrouter", {}))
    assert stored(one_server)["id"] == first


@pytest.fixture
def clients(monkeypatch: pytest.MonkeyPatch) -> list[str | None]:
    calls: list[str | None] = []

    class _Client:
        def __init__(self, route: Any) -> None:
            self.route = route

        async def acreate(self, **kwargs: Any) -> Any:
            calls.append((self.route.service or {}).get("id"))
            model = kwargs["response_model"]
            return model(**{n: ("x" if f.annotation is str else ["x"]) for n, f in model.model_fields.items()})

    monkeypatch.setattr(llm_routing, "build_llm_client", lambda route, **_: _Client(route))
    return calls


def _session() -> generator.SessionData:
    seg = generator.TranscriptSegment("self", "We starten in januari.", 0, 1000)
    return generator.SessionData("s1", 0, 1000, None, None, [], [], [], [], [], transcript=[seg])


def _config() -> DetectorConfig:
    return DetectorConfig(llm_provider="openrouter", llm_model="m0", llm_timeout_ms=5000)


def test_the_report_uses_the_chosen_service_ahead_of_report_llm_provider(clients, monkeypatch) -> None:
    sid = make("ollama", {"base_url": LOOP})
    monkeypatch.setenv("REPORT_LLM_PROVIDER", "openrouter")
    monkeypatch.setenv("REPORT_LLM_MODEL", "report-model")
    asyncio.run(enrich_report(_session(), _config(), recording_choice={"explicit": True, "id": sid, "tier": "local"}))
    assert clients == [sid]


def test_explicit_none_and_a_removed_service_skip_the_enrichment_without_any_client(clients, caplog) -> None:
    gone = make("ollama", {"base_url": LOOP})
    make("openrouter", {})
    reg.remove_service(gone)
    caplog.set_level(logging.INFO)
    removed = {"explicit": True, "id": gone, "tier": "local"}
    for choice, reason in ((NONE, "by the choice"), (removed, "no longer exists")):
        result = asyncio.run(enrich_report(_session(), _config(), recording_choice=choice))
        assert result == ReportEnrichment.fail_open() and reason in caplog.text
    assert clients == []


def test_an_unreadable_choice_skips_the_enrichment_but_the_report_completes(
    clients, tmp_path, monkeypatch, caplog
) -> None:
    monkeypatch.setattr(generator, "REPORTS_DIR", tmp_path / "reports")
    written = generator.write_report(_session())
    caplog.set_level(logging.WARNING)
    kw = {"detector_config": _config(), "aflevering": None, "client_slug": None, "choice_unreadable": True}
    asyncio.run(reports_main._finish_report(written, _session(), **kw))
    assert clients == [] and written.path.exists() and "unreadable" in caplog.text
