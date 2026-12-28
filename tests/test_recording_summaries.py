"""Summaries in a chosen form: generation through the report route, storage, reading, trash and erase."""

from __future__ import annotations

import datetime as dt
import json
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml

from oncue.core import llm_client as llm_client_mod
from oncue.core import recording_summaries as rs
from oncue.core import recording_trash as rt
from oncue.core import retention
from oncue.core.config import DetectorConfig
from oncue.core.llm_routing import TASKS, task_env_keys
from oncue.core.paths import resolve_app_resource

NOW = dt.datetime(2026, 11, 24, 12, 0, tzinfo=dt.UTC)
SESSION_ID = "20261101-100000"
_FORM_FIELDS = {
    "short": {"summary": " Een korte samenvatting. ", "action_items": ["Jan stuurt een offerte", " "]},
    "full": {
        "overview": "Overzicht",
        "topics": ["Prijs: te hoog"],
        "decisions": ["Start in januari"],
        "action_items": ["Jan stuurt een offerte"],
        "open_questions": ["Wie tekent?"],
    },
    "actions": {"action_items": ["Jan stuurt een offerte vrijdag"]},
}


class _Sdk:
    """Stands in for the provider SDK behind ``LLMClient``; the client seam itself stays real."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.error: Exception | None = None
        self.reply: Callable[[dict[str, Any]], Any] = self._answer

    @staticmethod
    def _answer(kwargs: dict[str, Any]) -> Any:
        model = kwargs["response_model"]
        return model(**_FORM_FIELDS[model.__name__.removeprefix("Summary_")])

    def build_client(self, provider: str, *, timeout_ms: int) -> object:
        return object()

    def build_create(self, client: object, provider: str):
        def _create(**kwargs: Any) -> Any:
            self.calls.append(kwargs)
            if self.error is not None:
                raise self.error
            return self.reply(kwargs)

        return _create

    def system_prompt(self) -> str:
        return self.calls[-1]["messages"][0]["content"] if isinstance(
            self.calls[-1]["messages"][0]["content"], str
        ) else json.dumps(self.calls[-1]["messages"][0]["content"])


@pytest.fixture(autouse=True)
def sdk(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> _Sdk:
    for task in TASKS:
        for key in task_env_keys(task):
            monkeypatch.delenv(key, raising=False)
    for key in ("LLM_PROVIDER", "LLM_MODEL", "PII_REDACTION", "TRUST_OWN_TENANT", "ALLOW_RAW_LLM_PII"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    fake = _Sdk()
    monkeypatch.setattr(llm_client_mod, "build_client", fake.build_client)
    monkeypatch.setattr(llm_client_mod, "build_create", fake.build_create)
    db, clients = tmp_path / "sessions.db", tmp_path / "clients"
    monkeypatch.setattr(retention, "_DEFAULT_SESSION_DB", db)
    monkeypatch.setattr(retention.context_docs, "UPLOAD_ROOT", clients)
    monkeypatch.setenv("DATA_RETENTION_DAYS", "0")
    from oncue.core.audit_ledger import NDJSONAuditWriter

    purge = retention._load_purge_session()
    monkeypatch.setitem(purge.__globals__, "get_audit_writer", lambda: NDJSONAuditWriter(tmp_path / "audit/log.ndjson"))
    monkeypatch.setitem(purge.__kwdefaults__, "audit_dir", tmp_path / "audit")
    monkeypatch.setitem(purge.__kwdefaults__, "case_db_path", tmp_path / "cases.db")
    return fake


def _config(**kwargs: Any) -> DetectorConfig:
    base: dict[str, Any] = {"llm_provider": "openrouter", "llm_model": "test-model", "call_language": "nl"}
    base.update(kwargs)
    return DetectorConfig(**base)


@pytest.fixture
def sessions(tmp_path: Path) -> Path:
    path = tmp_path / "sessions"
    path.mkdir()
    return path


def _session(sessions: Path, name: str = SESSION_ID) -> Path:
    path = sessions / name
    path.mkdir()
    (path / "transcript.md").write_text("[00:01] Ik: We starten in januari.\n", encoding="utf-8")
    (path / "metadata.json").write_text('{"title": "Gesprek"}', encoding="utf-8")
    return path


@pytest.mark.parametrize("form", ["short", "full", "actions"])
def test_each_form_writes_its_file(sessions: Path, sdk: _Sdk, form: str) -> None:
    session = _session(sessions)
    document = rs.generate_summary(session, form, detector_config=_config())
    stored = json.loads((session / "summaries" / f"{form}.json").read_text(encoding="utf-8"))
    assert stored == document
    assert stored["schema_version"] == rs.SCHEMA_VERSION
    assert stored["form"] == form
    assert stored["provider"] == "openrouter"
    assert stored["model"] == "test-model"
    assert dt.datetime.fromisoformat(stored["created_at"]).tzinfo is not None
    assert set(stored["fields"]) == set(_FORM_FIELDS[form])
    assert stored["fields"].get("summary", "x") == stored["fields"].get("summary", "x").strip()
    assert "" not in stored["fields"].get("action_items", [])
    assert " " not in stored["fields"].get("action_items", [])
    assert list((session / "summaries").glob("*.tmp")) == []


def test_prompt_comes_from_the_yaml_and_carries_the_language(sessions: Path, sdk: _Sdk) -> None:
    session = _session(sessions)
    forms = yaml.safe_load(resolve_app_resource(rs.FORMS_CONFIG).read_text(encoding="utf-8"))["forms"]
    for form in ("short", "full", "actions"):
        rs.generate_summary(session, form, detector_config=_config(call_language="nl"))
        prompt = sdk.system_prompt()
        assert " ".join(forms[form]["instructions"].split()) in " ".join(prompt.split())
        assert "Dutch" in prompt
    rs.generate_summary(session, "short", detector_config=_config(call_language="en"))
    assert "English" in sdk.system_prompt()
    assert sdk.calls[-1]["messages"][1]["content"].startswith("[00:01] Ik")


def test_model_failure_writes_nothing_and_raises(sessions: Path, sdk: _Sdk) -> None:
    session = _session(sessions)
    sdk.error = RuntimeError("provider down")
    with pytest.raises(rs.SummaryGenerationError, match="provider down"):
        rs.generate_summary(session, "short", detector_config=_config())
    assert not (session / "summaries").exists()


def test_empty_model_answer_writes_nothing(sessions: Path, sdk: _Sdk) -> None:
    session = _session(sessions)
    sdk.reply = lambda kwargs: None
    with pytest.raises(rs.SummaryGenerationError):
        rs.generate_summary(session, "short", detector_config=_config())
    assert not (session / "summaries").exists()


def test_provider_none_raises(sessions: Path) -> None:
    session = _session(sessions)
    with pytest.raises(rs.SummaryNoServiceError):
        rs.generate_summary(session, "short", detector_config=_config(llm_provider="none"))
    with pytest.raises(rs.SummaryNoServiceError):
        rs.ensure_ai_service(session, detector_config=_config(llm_provider="none"))
    rs.ensure_ai_service(session, detector_config=_config())
    assert not (session / "summaries").exists()


def test_failed_regeneration_keeps_the_earlier_summary(sessions: Path, sdk: _Sdk) -> None:
    session = _session(sessions)
    first = rs.generate_summary(session, "short", detector_config=_config())
    sdk.error = RuntimeError("boom")
    with pytest.raises(rs.SummaryGenerationError):
        rs.generate_summary(session, "short", detector_config=_config())
    assert rs.read_summary(session, "short") == first


def test_missing_or_blank_transcript_is_refused(sessions: Path, sdk: _Sdk) -> None:
    session = _session(sessions)
    (session / "transcript.md").write_text("  \n", encoding="utf-8")
    with pytest.raises(rs.SummaryTranscriptMissingError):
        rs.generate_summary(session, "short", detector_config=_config())
    (session / "transcript.md").unlink()
    with pytest.raises(rs.SummaryTranscriptMissingError):
        rs.generate_summary(session, "short", detector_config=_config())
    assert sdk.calls == []


def test_unknown_form_is_refused(sessions: Path) -> None:
    session = _session(sessions)
    for bad in ("../x", "", "detailed", None):
        with pytest.raises(rs.UnknownSummaryFormError):
            rs.generate_summary(session, bad, detector_config=_config())  # type: ignore[arg-type]
        with pytest.raises(rs.UnknownSummaryFormError):
            rs.read_summary(session, bad)  # type: ignore[arg-type]


def test_symlinked_summaries_folder_is_refused(sessions: Path, sdk: _Sdk, tmp_path: Path) -> None:
    session = _session(sessions)
    outside = tmp_path / "outside"
    outside.mkdir()
    os.symlink(outside, session / "summaries")
    with pytest.raises(rs.SummaryError, match="symlink"):
        rs.generate_summary(session, "short", detector_config=_config())
    with pytest.raises(rs.SummaryError, match="symlink"):
        rs.list_summary_forms(session)
    with pytest.raises(rs.SummaryError, match="symlink"):
        rs.read_summary(session, "short")
    assert list(outside.iterdir()) == []
    assert sdk.calls == []


def test_symlinked_summary_file_is_refused(sessions: Path, tmp_path: Path) -> None:
    session = _session(sessions)
    (session / "summaries").mkdir()
    outside = tmp_path / "outside.json"
    outside.write_text("{}")
    os.symlink(outside, session / "summaries" / "short.json")
    assert rs.list_summary_forms(session) == []
    with pytest.raises(rs.SummaryCorruptError):
        rs.read_summary(session, "short")
    with pytest.raises(rs.SummaryError):
        rs.generate_summary(session, "short", detector_config=_config())
    assert outside.read_text() == "{}"


def test_report_and_transcript_are_untouched(sessions: Path) -> None:
    session = _session(sessions)
    reports = sessions.parent / "reports"
    reports.mkdir()
    report = reports / f"2026-11-01T10-00-00_{SESSION_ID}_report.json"
    report.write_text(json.dumps({"short_summary": "Bestaand"}), encoding="utf-8")
    def snapshot() -> tuple[bytes, bytes, bytes]:
        return report.read_bytes(), (session / "transcript.md").read_bytes(), (session / "metadata.json").read_bytes()

    before = snapshot()
    for form in rs.form_ids():
        rs.generate_summary(session, form, detector_config=_config())
    assert snapshot() == before
    assert sorted(p.name for p in session.iterdir()) == ["metadata.json", "summaries", "transcript.md"]


def test_reader_lists_and_returns_forms(sessions: Path) -> None:
    session = _session(sessions)
    assert rs.list_summary_forms(session) == []
    rs.generate_summary(session, "actions", detector_config=_config())
    rs.generate_summary(session, "short", detector_config=_config())
    assert rs.list_summary_forms(session) == ["short", "actions"]
    assert rs.read_summary(session, "actions")["fields"] == {"action_items": ["Jan stuurt een offerte vrijdag"]}
    with pytest.raises(rs.SummaryNotFoundError):
        rs.read_summary(session, "full")


@pytest.mark.parametrize(
    "content",
    ["not json", "[]", '{"schema_version": 99, "form": "short", "fields": {}}',
     '{"schema_version": 1, "form": "full", "fields": {}}', '{"schema_version": 1, "form": "short"}'],
)
def test_corrupt_stored_summary_is_a_visible_error(sessions: Path, content: str) -> None:
    session = _session(sessions)
    (session / "summaries").mkdir()
    (session / "summaries" / "short.json").write_text(content, encoding="utf-8")
    with pytest.raises(rs.SummaryCorruptError):
        rs.read_summary(session, "short")


def test_labels_exist_in_every_catalogue() -> None:
    catalogs = Path(resolve_app_resource("config/i18n"))
    for path in catalogs.glob("*.yaml"):
        library = yaml.safe_load(path.read_text(encoding="utf-8"))["library"]
        for form in rs.form_ids():
            assert library[rs.form_label_key(form)]


def test_trash_and_restore_keep_summaries_and_erase_removes_them(sessions: Path) -> None:
    session = _session(sessions)
    for form in rs.form_ids():
        rs.generate_summary(session, form, detector_config=_config())
    rt.move_to_trash(sessions, SESSION_ID, now=NOW)
    assert not session.exists()
    assert rs.list_summary_forms(sessions / ".trash" / SESSION_ID) == ["short", "full", "actions"]
    rt.restore_from_trash(sessions, SESSION_ID)
    assert rs.list_summary_forms(session) == ["short", "full", "actions"]
    rt.move_to_trash(sessions, SESSION_ID, now=NOW)
    rt.delete_from_trash(sessions, SESSION_ID)
    assert not (sessions / ".trash" / SESSION_ID).exists()
    assert not session.exists()


@pytest.mark.parametrize("fields", [{}, {"summary": 3, "action_items": []}, {"summary": "x", "action_items": "y"}])
def test_read_refuses_fields_that_do_not_match_the_form(sessions: Path, fields: dict[str, Any]) -> None:
    session = _session(sessions)
    rs.generate_summary(session, "short", detector_config=_config())
    path = session / "summaries" / "short.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    document["fields"] = fields
    path.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(rs.SummaryCorruptError):
        rs.read_summary(session, "short")
