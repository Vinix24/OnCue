"""Tests for scripts/purge_session.py — AVG Art. 17 purge CLI."""
from __future__ import annotations

import json
import logging
import os
import sqlite3
import subprocess
import sys
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))

import purge_session as purge_module
import retention_purge
from purge_session import (
    purge_before_date,
    purge_lead,
    purge_session,
)

from oncue.auth import email_capture
from oncue.core import context_docs, file_lock
from oncue.core.audit_ledger import NDJSONAuditWriter
from oncue.core.session_store import DetectionRecord, SessionStore


def test_default_uploads_dir_is_context_docs_upload_root() -> None:
    """The klantenmap comes exclusively from context_docs.UPLOAD_ROOT (honours
    the KLANTEN_ROOT env override) -- never a second, independent default that
    could silently diverge and miss the gesprekken/ archive on purge."""
    assert purge_module._DEFAULT_UPLOADS_DIR is context_docs.UPLOAD_ROOT


class _CaptureWriter:
    def __init__(self) -> None:
        self.records: list[dict] = []

    def write(self, record: dict) -> None:
        self.records.append(record)


@pytest.fixture(autouse=True)
def _isolated_audit_writer(monkeypatch, tmp_path):
    """Keep every test off the real ``.vnx-data/audit`` ledger by default."""
    capture = _CaptureWriter()
    monkeypatch.setattr(purge_module, "get_audit_writer", lambda: capture)
    for fn in (purge_session, purge_before_date):
        monkeypatch.setitem(fn.__kwdefaults__, "case_db_path", tmp_path / "cases.db")
    return capture


def _make_audit_line(session_id: str) -> str:
    return json.dumps({"session_id": session_id, "event_type": "detection", "ts": "2026-01-01T00:00:00+00:00"})


# ---------------------------------------------------------------------------
# Dry-run: no changes
# ---------------------------------------------------------------------------


def test_dry_run_no_changes(tmp_path):
    db_path = tmp_path / "sessions.db"
    audit_dir = tmp_path / "audit"
    data_dir = tmp_path / "data"
    audit_dir.mkdir()
    data_dir.mkdir()

    store = SessionStore(db_path)
    store.create_session("dry-uuid-001", profile="sales")

    ndjson_path = audit_dir / "recruitment.ndjson"
    ndjson_path.write_text(_make_audit_line("dry-uuid-001") + "\n")

    transcript = data_dir / "dry-uuid-001.json"
    transcript.write_text('{"ok": true}')

    original_ndjson = ndjson_path.read_text()

    counts = purge_session(
        "dry-uuid-001",
        dry_run=True,
        db_path=db_path,
        audit_dir=audit_dir,
        data_dir=data_dir,
    )

    # Nothing must have changed
    assert ndjson_path.read_text() == original_ndjson
    assert transcript.exists()

    # But counts must reflect what would be deleted
    assert counts["sessions"] == 1
    assert counts["audit_lines"] == 1
    assert counts["transcript_files"] == 1


# ---------------------------------------------------------------------------
# Confirm: SQLite rows deleted
# ---------------------------------------------------------------------------


def test_confirm_deletes_sqlite_rows(tmp_path):
    db_path = tmp_path / "sessions.db"
    store = SessionStore(db_path)
    store.create_session("purge-uuid-001", profile="sales")
    store.append_detection(
        DetectionRecord(
            session_id="purge-uuid-001",
            ts=time.time(),
            type="pain_point",
            subcat="cost",
            confidence=0.9,
            text="too expensive",
        )
    )
    store.append_detection(
        DetectionRecord(
            session_id="purge-uuid-001",
            ts=time.time(),
            type="objection",
            subcat=None,
            confidence=0.8,
            text="not sure",
        )
    )

    counts = purge_session(
        "purge-uuid-001",
        dry_run=False,
        db_path=db_path,
        audit_dir=tmp_path / "audit",
        data_dir=tmp_path / "data",
    )

    assert counts["sessions"] == 1
    assert counts["detections"] == 2
    assert store.get_session_detections("purge-uuid-001") == []


# ---------------------------------------------------------------------------
# Confirm: transcript file unlinked
# ---------------------------------------------------------------------------


def test_confirm_unlinks_transcript_file(tmp_path):
    db_path = tmp_path / "sessions.db"
    data_dir = tmp_path / "data"
    data_dir.mkdir()

    store = SessionStore(db_path)
    store.create_session("file-uuid-001", profile="sales")

    transcript_json = data_dir / "file-uuid-001.json"
    transcript_txt = data_dir / "file-uuid-001.txt"
    transcript_json.write_text('{"transcript": "hello"}')
    transcript_txt.write_text("hello world")

    counts = purge_session(
        "file-uuid-001",
        dry_run=False,
        db_path=db_path,
        audit_dir=tmp_path / "audit",
        data_dir=data_dir,
    )

    assert counts["transcript_files"] == 2
    assert not transcript_json.exists()
    assert not transcript_txt.exists()


# ---------------------------------------------------------------------------
# Confirm: NDJSON audit lines filtered
# ---------------------------------------------------------------------------


def test_confirm_filters_ndjson_audit(tmp_path):
    audit_dir = tmp_path / "audit"
    audit_dir.mkdir()

    ndjson_path = audit_dir / "recruitment.ndjson"
    keep_line = _make_audit_line("other-session-999")
    remove_line = _make_audit_line("target-uuid-001")
    ndjson_path.write_text(keep_line + "\n" + remove_line + "\n")

    counts = purge_session(
        "target-uuid-001",
        dry_run=False,
        db_path=tmp_path / "sessions.db",
        audit_dir=audit_dir,
        data_dir=tmp_path / "data",
    )

    assert counts["audit_lines"] == 1

    remaining = [
        line for line in ndjson_path.read_text().splitlines() if line.strip()
    ]
    assert len(remaining) == 1
    record = json.loads(remaining[0])
    assert record["session_id"] == "other-session-999"


def test_confirm_purges_lead_by_email(tmp_path):
    leads_file = tmp_path / "leads.ndjson"
    leads_file.write_text(
        json.dumps({"email": "remove@example.com"}) + "\n"
        + json.dumps({"email": "keep@example.com"}) + "\n",
        encoding="utf-8",
    )

    removed = purge_lead(
        "REMOVE@example.com",
        dry_run=False,
        leads_file=leads_file,
    )

    assert removed == 1
    assert "remove@example.com" not in leads_file.read_text(encoding="utf-8")
    assert "keep@example.com" in leads_file.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# Invalid session ID — no rows deleted
# ---------------------------------------------------------------------------


def test_invalid_session_id_returns_error(tmp_path):
    db_path = tmp_path / "sessions.db"
    SessionStore(db_path)  # creates empty DB

    counts = purge_session(
        "non-existent-uuid-0000",
        dry_run=False,
        db_path=db_path,
        audit_dir=tmp_path / "audit",
        data_dir=tmp_path / "data",
    )

    assert counts["sessions"] == 0
    assert counts["detections"] == 0
    assert counts["transcript_files"] == 0
    assert counts["audit_lines"] == 0


def test_unsafe_session_id_is_rejected(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    marker = outside / "keep.txt"
    marker.write_text("keep", encoding="utf-8")

    with pytest.raises(ValueError, match="safe filename segment"):
        purge_session(
            "../outside",
            dry_run=False,
            db_path=tmp_path / "sessions.db",
            audit_dir=tmp_path / "audit",
            data_dir=tmp_path / "sessions",
        )

    assert marker.exists()


def test_confirm_writes_purge_audit_event(monkeypatch, tmp_path):
    """A confirmed purge emits a non-PII purge audit event via the tiered writer."""
    db_path = tmp_path / "sessions.db"
    SessionStore(db_path).create_session("audit-uuid-001", profile="sales")

    capture = _CaptureWriter()
    monkeypatch.setattr(purge_module, "get_audit_writer", lambda: capture)

    counts = purge_session(
        "audit-uuid-001",
        dry_run=False,
        db_path=db_path,
        audit_dir=tmp_path / "audit",
        data_dir=tmp_path / "data",
    )

    assert counts["sessions"] == 1
    assert len(capture.records) == 1
    record = capture.records[0]
    assert record["event_type"] == "purge"
    assert record["session_id"] == "audit-uuid-001"
    assert record["purged"]["sessions"] == 1


def test_dry_run_does_not_write_purge_audit_event(monkeypatch, tmp_path):
    """Dry-run purges must not emit a purge audit event."""
    db_path = tmp_path / "sessions.db"
    SessionStore(db_path).create_session("dry-audit-uuid-001", profile="sales")

    capture = _CaptureWriter()
    monkeypatch.setattr(purge_module, "get_audit_writer", lambda: capture)

    purge_session(
        "dry-audit-uuid-001",
        dry_run=True,
        db_path=db_path,
        audit_dir=tmp_path / "audit",
        data_dir=tmp_path / "data",
    )

    assert capture.records == []


def test_confirm_purges_all_session_resources(tmp_path):
    session_id = "all-resources-001"
    db_path = tmp_path / "sessions.db"
    case_db_path = tmp_path / "cases.db"
    data_dir = tmp_path / "sessions"
    reports_dir = tmp_path / "reports"
    uploads_dir = tmp_path / "clients"

    SessionStore(db_path).create_session(session_id, profile="sales")
    with sqlite3.connect(case_db_path) as conn:
        conn.execute("CREATE TABLE call_sessions (id TEXT PRIMARY KEY)")
        conn.execute("INSERT INTO call_sessions (id) VALUES (?)", (session_id,))

    session_dir = data_dir / session_id
    session_dir.mkdir(parents=True)
    (session_dir / "self.wav").write_bytes(b"audio")
    upload = uploads_dir / "acme" / "context.md"
    upload.parent.mkdir(parents=True)
    upload.write_text("context", encoding="utf-8")
    (session_dir / "context_docs.json").write_text(
        json.dumps({"paths": [str(upload)]}),
        encoding="utf-8",
    )
    reports_dir.mkdir()
    report = reports_dir / f"2026-06-11_{session_id}_report.json"
    report.write_text("{}", encoding="utf-8")

    counts = purge_session(
        session_id,
        dry_run=False,
        db_path=db_path,
        audit_dir=tmp_path / "audit",
        data_dir=data_dir,
        case_db_path=case_db_path,
        reports_dir=reports_dir,
        uploads_dir=uploads_dir,
    )

    assert counts["sessions"] == 1
    assert counts["call_sessions"] == 1
    assert counts["reports"] == 1
    assert counts["context_uploads"] == 1
    assert counts["transcript_files"] == 2
    assert not session_dir.exists()
    assert not upload.exists()
    assert not report.exists()
    with sqlite3.connect(case_db_path) as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM call_sessions WHERE id = ?", (session_id,)
        ).fetchone()[0] == 0


def test_confirm_purges_the_readable_transcript_next_to_the_report(tmp_path):
    session_id = "readable-001"
    db_path = tmp_path / "sessions.db"
    reports_dir = tmp_path / "reports"
    reports_dir.mkdir()
    SessionStore(db_path).create_session(session_id, profile="sales")
    report = reports_dir / f"2026-06-11_{session_id}_report.json"
    transcript = reports_dir / f"2026-06-11_{session_id}_transcript.md"
    other = reports_dir / "2026-06-11_other-session_transcript.md"
    for path in (report, transcript, other):
        path.write_text("x", encoding="utf-8")

    dry = purge_session(
        session_id,
        dry_run=True,
        db_path=db_path,
        audit_dir=tmp_path / "audit",
        data_dir=tmp_path / "sessions",
        reports_dir=reports_dir,
    )
    assert dry["reports"] == 2
    assert transcript.exists()

    counts = purge_session(
        session_id,
        dry_run=False,
        db_path=db_path,
        audit_dir=tmp_path / "audit",
        data_dir=tmp_path / "sessions",
        reports_dir=reports_dir,
    )

    assert counts["reports"] == 2
    assert not report.exists()
    assert not transcript.exists()
    assert other.exists()


# ---------------------------------------------------------------------------
# Bulk purge --before-date
# ---------------------------------------------------------------------------


def test_bulk_purge_before_date(tmp_path):
    db_path = tmp_path / "sessions.db"
    store = SessionStore(db_path)

    # Create two old sessions and one recent session
    store.create_session("old-uuid-001", profile="sales")
    store.create_session("old-uuid-002", profile="recruitment")

    # Manually set start_ts to past for old sessions
    import sqlite3

    conn = sqlite3.connect(str(db_path))
    past_ts = datetime(2025, 1, 1, tzinfo=UTC).timestamp()
    conn.execute("UPDATE sessions SET start_ts=? WHERE id IN (?,?)", (past_ts, "old-uuid-001", "old-uuid-002"))
    conn.commit()
    conn.close()

    store.create_session("recent-uuid-001", profile="sales")  # current time

    cutoff = datetime(2026, 1, 1, tzinfo=UTC)

    totals = purge_before_date(
        cutoff,
        dry_run=False,
        db_path=db_path,
        audit_dir=tmp_path / "audit",
        data_dir=tmp_path / "data",
    )

    assert totals["sessions"] == 2

    # Recent session must still exist
    conn2 = sqlite3.connect(str(db_path))
    remaining = conn2.execute("SELECT id FROM sessions").fetchall()
    conn2.close()
    remaining_ids = [r[0] for r in remaining]
    assert "recent-uuid-001" in remaining_ids
    assert "old-uuid-001" not in remaining_ids
    assert "old-uuid-002" not in remaining_ids


# ---------------------------------------------------------------------------
# klantmap-als-eenheid D3: klant archief + dossier auto-save + manual dossier
# ---------------------------------------------------------------------------


def test_purge_session_removes_klant_archief_for_that_session_only(tmp_path):
    session_id = "archief-sess-001"
    db_path = tmp_path / "sessions.db"
    uploads_dir = tmp_path / "clients"

    SessionStore(db_path).create_session(session_id, client_slug="acme")

    archive_root = uploads_dir / "acme" / "gesprekken"
    this_session_dir = archive_root / f"2026-09-28-{session_id}"
    this_session_dir.mkdir(parents=True)
    (this_session_dir / "transcript.md").write_text("call transcript", encoding="utf-8")
    (this_session_dir / "rapport.json").write_text("{}", encoding="utf-8")

    other_session_dir = archive_root / "2026-09-01-other-sess-002"
    other_session_dir.mkdir(parents=True)
    (other_session_dir / "transcript.md").write_text("other call", encoding="utf-8")

    counts = purge_session(
        session_id,
        dry_run=False,
        db_path=db_path,
        audit_dir=tmp_path / "audit",
        data_dir=tmp_path / "data",
        uploads_dir=uploads_dir,
    )

    assert counts["klant_archief"] == 2
    assert not this_session_dir.exists()
    assert other_session_dir.is_dir()
    assert (other_session_dir / "transcript.md").read_text(encoding="utf-8") == "other call"


def test_purge_session_removes_own_dossier_auto_save_only(tmp_path):
    session_id = "dossier-sess-001"
    db_path = tmp_path / "sessions.db"
    uploads_dir = tmp_path / "clients"

    SessionStore(db_path).create_session(session_id, client_slug="acme")

    dossier_dir = uploads_dir / "acme" / "dossier"
    dossier_dir.mkdir(parents=True)
    auto_save = dossier_dir / f"2026-09-28T10-00-00_{session_id}_transcript.md"
    auto_save.write_text("auto-saved transcript", encoding="utf-8")
    manual_note = dossier_dir / "manual-note.md"
    manual_note.write_text("hand-curated dossier note", encoding="utf-8")
    other_auto_save = dossier_dir / "2026-09-01T09-00-00_other-sess-002_transcript.md"
    other_auto_save.write_text("other session's auto-save", encoding="utf-8")

    counts = purge_session(
        session_id,
        dry_run=False,
        db_path=db_path,
        audit_dir=tmp_path / "audit",
        data_dir=tmp_path / "data",
        uploads_dir=uploads_dir,
    )

    assert counts["klant_dossier_auto_save"] == 1
    assert not auto_save.exists()
    assert manual_note.is_file()
    assert other_auto_save.is_file()


def test_purge_session_context_upload_never_deletes_manual_dossier_file(tmp_path):
    """A session's context-doc manifest can reference an existing file anywhere
    under the uploads root (resolve_context_doc_ids accepts any existing file,
    e.g. a reused prior dossier note) -- but purging that ONE session must never
    delete a client's hand-curated dossier material as a side effect."""
    session_id = "manifest-sess-001"
    db_path = tmp_path / "sessions.db"
    data_dir = tmp_path / "data"
    uploads_dir = tmp_path / "clients"

    SessionStore(db_path).create_session(session_id, client_slug="acme")

    manual_dossier_file = uploads_dir / "acme" / "dossier" / "manual-note.md"
    manual_dossier_file.parent.mkdir(parents=True)
    manual_dossier_file.write_text("hand-curated dossier note", encoding="utf-8")

    session_dir = data_dir / session_id
    session_dir.mkdir(parents=True)
    (session_dir / "context_docs.json").write_text(
        json.dumps({"paths": [str(manual_dossier_file)]}),
        encoding="utf-8",
    )

    counts = purge_session(
        session_id,
        dry_run=False,
        db_path=db_path,
        audit_dir=tmp_path / "audit",
        data_dir=data_dir,
        uploads_dir=uploads_dir,
    )

    assert counts["context_uploads"] == 0
    assert manual_dossier_file.is_file()
    assert manual_dossier_file.read_text(encoding="utf-8") == "hand-curated dossier note"


def test_purge_session_context_upload_never_deletes_other_sessions_archief(tmp_path):
    """Same guard as above, for a manifest that reused another session's
    gesprekken/ archive file instead of a dossier note."""
    session_id = "manifest-sess-002"
    db_path = tmp_path / "sessions.db"
    data_dir = tmp_path / "data"
    uploads_dir = tmp_path / "clients"

    SessionStore(db_path).create_session(session_id, client_slug="acme")

    archived_transcript = (
        uploads_dir / "acme" / "gesprekken" / "2026-09-01-other-sess-002" / "transcript.md"
    )
    archived_transcript.parent.mkdir(parents=True)
    archived_transcript.write_text("archived call content", encoding="utf-8")

    session_dir = data_dir / session_id
    session_dir.mkdir(parents=True)
    (session_dir / "context_docs.json").write_text(
        json.dumps({"paths": [str(archived_transcript)]}),
        encoding="utf-8",
    )

    counts = purge_session(
        session_id,
        dry_run=False,
        db_path=db_path,
        audit_dir=tmp_path / "audit",
        data_dir=data_dir,
        uploads_dir=uploads_dir,
    )

    assert counts["context_uploads"] == 0
    assert archived_transcript.is_file()


# ---------------------------------------------------------------------------
# Notetaker sessions (data/sessions/<timestamp>/, never in sessions.db)
# ---------------------------------------------------------------------------


def _notetaker_folder(root: Path, name: str, *, markers: tuple[str, ...] = ()) -> Path:
    folder = root / name
    folder.mkdir(parents=True)
    (folder / "metadata.json").write_text("{}", encoding="utf-8")
    (folder / "transcript.md").write_text("transcript", encoding="utf-8")
    for marker in markers:
        (folder / marker).touch()
    return folder


def _sweep(tmp_path: Path, monkeypatch, days: int):
    from oncue.core import retention

    monkeypatch.setenv("DATA_RETENTION_DAYS", str(days))
    sessions = tmp_path / "sessions"
    sessions.mkdir(exist_ok=True)
    totals = retention.run_retention_sweep(
        now=datetime.now(UTC),
        sessions_dir=sessions,
        reports_dir=tmp_path / "reports",
        db_path=tmp_path / "sessions.db",
        uploads_dir=tmp_path / "uploads",
    )
    return totals, sessions


def _notetaker_name(days_ago: int) -> str:
    return (datetime.now(UTC) - timedelta(days=days_ago)).astimezone().strftime("%Y%m%d-%H%M%S")


def test_retention_removes_an_old_notetaker_session(tmp_path, monkeypatch, caplog):
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    old = _notetaker_folder(sessions, _notetaker_name(100))
    recent = _notetaker_folder(sessions, _notetaker_name(1))

    with caplog.at_level(logging.INFO, logger="purge_session"):
        totals, _ = _sweep(tmp_path, monkeypatch, 30)

    assert totals["notetaker_sessions"] == 1
    assert not old.exists()
    assert recent.exists()
    assert caplog.text.count(old.name) == 1


@pytest.mark.parametrize("marker", [".recording", ".transcribe-pending"])
def test_retention_skips_a_recording_or_pending_notetaker_session(tmp_path, monkeypatch, marker):
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    folder = _notetaker_folder(sessions, _notetaker_name(100), markers=(marker,))

    totals, _ = _sweep(tmp_path, monkeypatch, 30)

    assert totals["notetaker_sessions"] == 0
    assert folder.exists()


def test_retention_disabled_removes_no_notetaker_session(tmp_path, monkeypatch):
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    folder = _notetaker_folder(sessions, _notetaker_name(100))

    result, _ = _sweep(tmp_path, monkeypatch, 0)

    assert result is None
    assert folder.exists()


class _ExistenceCheckWriter:
    """Captures the audit record and whether the folder still existed at write time."""

    def __init__(self, sessions: Path) -> None:
        self._sessions = sessions
        self.records: list[dict] = []
        self.existed_at_write: dict[str, bool] = {}

    def write(self, record: dict) -> None:
        self.records.append(record)
        self.existed_at_write[record["session_id"]] = (
            self._sessions / record["session_id"]
        ).is_dir()


def test_notetaker_purge_audits_each_folder_before_removal(tmp_path, monkeypatch):
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    first = _notetaker_folder(sessions, _notetaker_name(100))
    second = _notetaker_folder(sessions, _notetaker_name(120))
    cutoff = datetime.now(UTC) - timedelta(days=30)

    writer = _ExistenceCheckWriter(sessions)
    monkeypatch.setattr(purge_module, "get_audit_writer", lambda: writer)

    removed = purge_module._purge_notetaker_sessions(sessions, cutoff, dry_run=False)

    assert removed == 2
    assert not first.exists()
    assert not second.exists()
    assert {record["session_id"] for record in writer.records} == {first.name, second.name}
    for record in writer.records:
        assert record["event_type"] == "purge"
        assert record["reason"] == "retention"
        assert record["cutoff"] == cutoff.date().isoformat()
        assert "ts" in record
        # Written BEFORE the rmtree: the folder must still be there at write time.
        assert writer.existed_at_write[record["session_id"]] is True


def test_notetaker_purge_dry_run_writes_no_audit_record(tmp_path, monkeypatch):
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    folder = _notetaker_folder(sessions, _notetaker_name(100))
    cutoff = datetime.now(UTC) - timedelta(days=30)

    writer = _CaptureWriter()
    monkeypatch.setattr(purge_module, "get_audit_writer", lambda: writer)

    removed = purge_module._purge_notetaker_sessions(sessions, cutoff, dry_run=True)

    assert removed == 1
    assert folder.exists()
    assert writer.records == []


def test_notetaker_purge_continues_when_audit_write_fails(tmp_path, monkeypatch, caplog):
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    folder = _notetaker_folder(sessions, _notetaker_name(100))
    cutoff = datetime.now(UTC) - timedelta(days=30)

    class _FailingWriter:
        def write(self, record: dict) -> None:
            raise RuntimeError("audit ledger unavailable")

    monkeypatch.setattr(purge_module, "get_audit_writer", lambda: _FailingWriter())

    with caplog.at_level(logging.ERROR, logger="purge_session"):
        removed = purge_module._purge_notetaker_sessions(sessions, cutoff, dry_run=False)

    assert removed == 1
    assert not folder.exists()
    assert "notetaker purge audit write failed" in caplog.text


@pytest.mark.skipif(not hasattr(time, "tzset"), reason="needs time.tzset for a fixed TZ")
def test_notetaker_winter_folder_is_compared_with_its_own_offset(tmp_path, monkeypatch):
    """Across a DST change the folder's OWN offset must be used, not today's.

    The folder is 10:00 local on a winter day: 09:00 UTC. The cutoff 08:30 UTC
    keeps it. The old code applied "now" (a summer day, +02:00) to every folder,
    turning 10:00 into 08:00 UTC and deleting it an hour early.
    """
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    folder = _notetaker_folder(sessions, "20260115-100000")

    monkeypatch.setenv("TZ", "Europe/Amsterdam")
    time.tzset()
    try:
        # Guard: the host tz database must actually provide CET/CEST.
        if datetime(2026, 1, 15, 10, 0).astimezone().utcoffset() != timedelta(hours=1):
            pytest.skip("host tz database has no Europe/Amsterdam CET")
        summer_now = datetime(2026, 7, 1, 12, 0).astimezone()
        if summer_now.utcoffset() != timedelta(hours=2):
            pytest.skip("host tz database has no Europe/Amsterdam CEST")

        class _FakeDatetime:
            """today() stands in for the old code's summer "now"."""

            @classmethod
            def now(cls, tz=None):
                return summer_now if tz is None else datetime.now(tz)

            @classmethod
            def strptime(cls, value, fmt):
                return datetime.strptime(value, fmt)

        monkeypatch.setattr(purge_module, "datetime", _FakeDatetime)

        cutoff = datetime(2026, 1, 15, 8, 30, tzinfo=UTC)
        removed = purge_module._purge_notetaker_sessions(sessions, cutoff, dry_run=False)
    finally:
        monkeypatch.delenv("TZ", raising=False)
        time.tzset()

    # New code: 10:00 CET == 09:00 UTC, not before 08:30 -> kept.
    assert removed == 0
    assert folder.is_dir()


@pytest.mark.parametrize(("parent", "suffix"), [(".trash", ""), (".trash", "-k3m7qz"), ("", "-k3m7qz")])
def test_retention_also_purges_old_trashed_recordings(tmp_path, monkeypatch, parent, suffix):
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    old = _notetaker_folder(sessions / parent, _notetaker_name(100) + suffix)
    recent = _notetaker_folder(sessions / parent, _notetaker_name(1) + suffix)
    _notetaker_folder(sessions / parent, "0b5e1c3a-9f2d-4c1e-8a7b-6d5e4f3a2b1c")  # no time in the name: kept

    if parent == ".trash":
        for entry in (old, recent):
            (entry / ".trashed-at").write_text(datetime.now(UTC).isoformat())
    totals, _ = _sweep(tmp_path, monkeypatch, 30)

    assert totals["trash_sessions" if parent else "notetaker_sessions"] == 1
    assert not old.exists()
    assert recent.exists()


@pytest.mark.parametrize("name", ["20261101-100000", "20261101-100000-k3m7qz"])
def test_session_erasure_finds_a_trashed_recording(tmp_path, name):
    data_dir = tmp_path / "sessions"
    trashed = _notetaker_folder(data_dir / ".trash", name)

    counts = purge_module.purge_session(
        name,
        dry_run=False,
        db_path=tmp_path / "none.db",
        audit_dir=tmp_path / "audit",
        data_dir=data_dir,
        case_db_path=tmp_path / "none-case.db",
        reports_dir=tmp_path / "reports",
        uploads_dir=tmp_path / "uploads",
    )

    assert counts["transcript_files"] == 2
    assert not trashed.exists()


@pytest.fixture(params=[retention_purge, purge_module], ids=["cron", "before-date"])
def bulk_cli(request, tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_RETENTION_DAYS", "30")
    for key, name in {"db_path": "DB", "audit_dir": "AUDIT_DIR", "data_dir": "DATA_DIR",
                      "case_db_path": "CASE_DB", "reports_dir": "REPORTS_DIR", "uploads_dir": "UPLOADS_DIR"}.items():
        path = tmp_path / key
        monkeypatch.setattr(purge_module, "_DEFAULT_" + name, path)
        monkeypatch.setitem(purge_before_date.__kwdefaults__, key, path)
        monkeypatch.setitem(purge_module.purge_trash.__kwdefaults__, key, path)
    args = ["--before-date", datetime.now(UTC).date().isoformat()] if request.param is purge_module else []
    monkeypatch.setattr(sys, "argv", ["purge", *args, "--confirm"])
    return request.param.main


@pytest.mark.parametrize("dry_run", [True, False])
def test_bulk_cli_sweeps_expired_trash_and_linked_data(bulk_cli, tmp_path, monkeypatch, capsys, dry_run):
    sessions = tmp_path / "data_dir"
    old = _notetaker_folder(sessions / ".trash", "20200101-100000")
    recent = _notetaker_folder(sessions / ".trash", _notetaker_name(1))
    for entry in (old, recent):
        (entry / ".trashed-at").write_text(datetime.now(UTC).isoformat())
    report = tmp_path / "reports_dir" / f"20200101_{old.name}_report.json"
    report.parent.mkdir()
    report.write_text(json.dumps({"session_id": old.name}))
    if dry_run:
        monkeypatch.setattr(sys, "argv", sys.argv[:-1])
    assert bulk_cli() == 0
    assert "trash_sessions: 1" in capsys.readouterr().out
    assert (old / "transcript.md").exists() == dry_run
    assert report.exists() == dry_run
    assert (recent / "transcript.md").is_file()


def test_bulk_cli_continues_after_one_session_fails(bulk_cli, tmp_path, caplog, capsys):
    db = tmp_path / "db_path"
    store = SessionStore(db)
    for sid in ("good-first", "20200101-100000", "good-last"):
        store.create_session(sid)
        folder = _notetaker_folder(tmp_path / "data_dir", sid)
        if sid == "20200101-100000":  # failed erasure: the later folder sweep must keep it for a retry
            (folder / "context_docs.json").write_text("corrupt")
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE sessions SET start_ts=0")
    assert bulk_cli() == 1
    assert "failed_sessions: 1" in capsys.readouterr().out
    assert "20200101-100000" in caplog.text
    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT id FROM sessions").fetchall() == [("20200101-100000",)]
    assert (tmp_path / "data_dir" / "20200101-100000" / "context_docs.json").read_text() == "corrupt"


def _trash_entry(sessions: Path, name: str, days_ago: int) -> Path:
    entry = _notetaker_folder(sessions / ".trash", name)
    (entry / ".trashed-at").write_text((datetime.now(UTC) - timedelta(days=days_ago)).isoformat())
    return entry


def test_cron_expires_trash_when_global_retention_is_off(bulk_cli, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("DATA_RETENTION_DAYS", "0")
    if bulk_cli is purge_module.main:
        pytest.skip("the --before-date CLI always has a cutoff")
    sessions = tmp_path / "data_dir"
    old = _trash_entry(sessions, "20200101-100000", 31)
    recent = _trash_entry(sessions, "20200102-100000", 29)
    assert bulk_cli() == 0
    assert "trash_sessions: 1" in capsys.readouterr().out
    assert not old.exists()
    assert recent.is_dir()


def test_cli_fails_and_names_the_entry_when_trash_erasure_fails(bulk_cli, tmp_path, caplog, capsys):
    entry = _trash_entry(tmp_path / "data_dir", "20200101-100000", 31)
    (entry / "context_docs.json").write_text("corrupt")
    assert bulk_cli() == 1
    assert "failed_sessions: 1" in capsys.readouterr().out
    assert "20200101-100000" in caplog.text
    assert (entry / "context_docs.json").read_text() == "corrupt"


def test_cli_fails_closed_on_a_symlinked_trash(bulk_cli, tmp_path, capsys):
    sessions = tmp_path / "data_dir"
    real = tmp_path / "elsewhere"
    old = _notetaker_folder(real, "20200101-100000")
    (old / ".trashed-at").write_text((datetime.now(UTC) - timedelta(days=99)).isoformat())
    live = _notetaker_folder(sessions, "20200202-100000")
    (sessions / ".trash").symlink_to(real, target_is_directory=True)
    assert bulk_cli() == 1
    assert "symlinked trash" in capsys.readouterr().err
    assert (old / "transcript.md").is_file()
    assert (live / "transcript.md").is_file()


def test_held_lock_is_a_clean_retryable_failure(tmp_path, monkeypatch, capsys):
    import fcntl

    leads = tmp_path / "leads.ndjson"
    leads.write_text(json.dumps({"email": "a@example.com"}) + "\n")
    monkeypatch.setattr(purge_module, "LOCK_WAIT_SECONDS", 0.2, raising=False)
    monkeypatch.setattr(sys, "argv", ["purge", "--email", "a@example.com", "--leads-file", str(leads), "--confirm"])
    with (tmp_path / "leads.ndjson.lock").open("a+b") as holder:
        fcntl.flock(holder, fcntl.LOCK_EX)
        assert purge_module.main() == 1
        err = capsys.readouterr().err
        assert len(err.strip().splitlines()) == 1
        assert "Traceback" not in err
        assert "locked" in err
        assert leads.read_text().strip()
    assert purge_module.main() == 0
    assert leads.read_text() == ""


def test_session_cli_reports_an_oserror_without_traceback(tmp_path, monkeypatch, capsys):
    def broken(*args, **kwargs):
        raise OSError("database is corrupt")

    monkeypatch.setattr(purge_module, "purge_session", broken)
    monkeypatch.setattr(sys, "argv", ["purge", "--session-id", "20200101-100000", "--confirm"])
    assert purge_module.main() == 1
    err = capsys.readouterr().err
    assert "database is corrupt" in err
    assert len(err.strip().splitlines()) == 1


@pytest.mark.parametrize("kind", ["lead", "ndjson"])
def test_concurrent_purges_both_stay_erased(tmp_path, monkeypatch, kind):
    key, path = ("email", tmp_path / "leads.ndjson") if kind == "lead" else ("session_id", tmp_path / "a.ndjson")
    path.write_text("".join(json.dumps({key: v}) + "\n" for v in ("a@x.nl", "b@x.nl", "keep@x.nl")))

    def purge(value):
        if kind == "lead":
            return purge_lead(value, dry_run=False, leads_file=path)
        return purge_module._purge_ndjson(path, value, dry_run=False)

    waiting, real_wait, real_replace, second = threading.Event(), file_lock.lock_exclusive_wait, os.replace, []

    def wait(target, *, timeout):  # the second purge signals once it waits on the lock
        if threading.current_thread() is not threading.main_thread():
            waiting.set()
        real_wait(target, timeout=timeout)

    def replace(src, dst):  # the first purge holds the lock here and starts the second
        if not second:
            second.append(threading.Thread(target=purge, args=("b@x.nl",)))
            second[0].start()
            assert waiting.wait(5)
            time.sleep(0.2)
        real_replace(src, dst)

    monkeypatch.setattr(file_lock, "lock_exclusive_wait", wait)
    monkeypatch.setattr(purge_module.os, "replace", replace)
    assert purge("a@x.nl") == 1
    second[0].join(10)
    assert [json.loads(line)[key] for line in path.read_text().splitlines()] == ["keep@x.nl"]


def test_lock_file_left_by_a_killed_process_does_not_block(tmp_path, monkeypatch):
    leads = tmp_path / "leads.ndjson"
    leads.write_text(json.dumps({"email": "a@example.com"}) + "\n")
    code = "import fcntl,sys,time; f=open(sys.argv[1],'a+b'); fcntl.flock(f,2); print(1,flush=True); time.sleep(60)"
    argv = [sys.executable, "-c", code, str(tmp_path / "leads.ndjson.lock")]
    with subprocess.Popen(argv, stdout=subprocess.PIPE) as p:
        assert p.stdout.readline().strip() == b"1"
        p.kill()
    monkeypatch.setattr(purge_module, "LOCK_WAIT_SECONDS", 0.5)
    assert (tmp_path / "leads.ndjson.lock").exists()
    assert purge_lead("a@example.com", dry_run=False, leads_file=leads) == 1


@pytest.mark.parametrize("kind", ["audit", "lead"])
def test_append_during_a_purge_survives(tmp_path, monkeypatch, kind):
    key, path = ("email", tmp_path / "leads.ndjson") if kind == "lead" else ("session_id", tmp_path / "a.ndjson")
    path.write_text("".join(json.dumps({key: v}) + "\n" for v in ("a@x.nl", "keep@x.nl")))
    monkeypatch.setattr(email_capture, "LEADS_FILE", path)

    def append():
        if kind == "lead":
            email_capture._append_lead({key: "new@x.nl"})
        else:
            NDJSONAuditWriter(path).write({key: "new@x.nl"})

    real_replace, appender = os.replace, threading.Thread(target=append)

    def replace(src, dst):  # the purge has read the file; let the appender run first
        appender.start()
        appender.join(0.5)  # unlocked: it finishes here; locked: it waits for the purge
        real_replace(src, dst)

    monkeypatch.setattr(purge_module.os, "replace", replace)
    if kind == "lead":
        assert purge_lead("a@x.nl", dry_run=False, leads_file=path) == 1
    else:
        assert purge_module._purge_ndjson(path, "a@x.nl", dry_run=False) == 1
    appender.join(10)
    assert [json.loads(line)[key] for line in path.read_text().splitlines()] == ["keep@x.nl", "new@x.nl"]
