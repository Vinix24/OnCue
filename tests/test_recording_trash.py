"""The notetaker trash: delete, restore, delete for good, retention deadlines, refusals."""

from __future__ import annotations

import datetime as dt
import json
import os
import shutil
import sqlite3
from pathlib import Path

import pytest

from oncue.core import recording_trash as rt
from oncue.core import retention
from oncue.core.recording_library import InvalidRecordingIdError, list_recording_rows, session_summary, started_at
from oncue.core.retention import run_retention_sweep
from oncue.core.session_store import SessionStore

NOW = dt.datetime(2026, 11, 24, 12, 0, tzinfo=dt.UTC)


@pytest.fixture(autouse=True)
def retention_paths(tmp_path: Path, monkeypatch) -> tuple[Path, Path]:
    db, clients = tmp_path / "sessions.db", tmp_path / "clients"
    monkeypatch.setattr(retention, "_DEFAULT_SESSION_DB", db)
    monkeypatch.setattr(retention.context_docs, "UPLOAD_ROOT", clients)
    monkeypatch.setenv("DATA_RETENTION_DAYS", "0")
    from oncue.core.audit_ledger import NDJSONAuditWriter
    purge = retention._load_purge_session()
    monkeypatch.setitem(purge.__globals__, "get_audit_writer", lambda: NDJSONAuditWriter(tmp_path / "audit/log.ndjson"))
    monkeypatch.setitem(purge.__kwdefaults__, "audit_dir", tmp_path / "audit")
    monkeypatch.setitem(purge.__kwdefaults__, "case_db_path", tmp_path / "cases.db")
    return db, clients


def _session(sessions: Path, name: str, *markers: str) -> Path:
    path = sessions / name
    path.mkdir(parents=True)
    (path / "transcript.md").write_text(f"[00:01] Me: hello from {name}\n")
    (path / "metadata.json").write_text('{"title": "Call ' + name + '"}')
    for marker in markers:
        (path / marker).write_text("")
    return path


@pytest.fixture
def sessions(tmp_path: Path) -> Path:
    path = tmp_path / "sessions"
    path.mkdir()
    return path


def _ids(sessions: Path) -> list[str]:
    return sorted(row["id"] for row in list_recording_rows(sessions))


def test_delete_moves_to_trash_and_listing_skips_it(sessions: Path) -> None:
    _session(sessions, "20261101-100000")
    _session(sessions, "20261102-100000")
    rt.move_to_trash(sessions, "20261101-100000", now=NOW)
    assert _ids(sessions) == ["20261102-100000"]
    assert not (sessions / "20261101-100000").exists()
    assert [row["id"] for row in rt.list_trash(sessions)] == ["20261101-100000"]
    assert rt.list_trash(sessions)[0]["trashed_at"] == NOW.isoformat()
    assert list_recording_rows(sessions, query="20261101") == []


def test_restore_brings_it_back_intact(sessions: Path) -> None:
    original = _session(sessions, "20261101-100000")
    (original / "mic.wav").write_bytes(b"audio")
    rt.move_to_trash(sessions, "20261101-100000", now=NOW)
    rt.restore_from_trash(sessions, "20261101-100000")
    assert _ids(sessions) == ["20261101-100000"]
    assert sorted(p.name for p in original.iterdir()) == ["metadata.json", "mic.wav", "transcript.md"]
    assert (original / "mic.wav").read_bytes() == b"audio"
    assert rt.list_trash(sessions) == []


def test_restore_refuses_when_the_id_is_taken(sessions: Path) -> None:
    _session(sessions, "20261101-100000")
    rt.move_to_trash(sessions, "20261101-100000", now=NOW)
    _session(sessions, "20261101-100000")
    with pytest.raises(rt.RecordingConflictError):
        rt.restore_from_trash(sessions, "20261101-100000")
    assert [row["id"] for row in rt.list_trash(sessions)] == ["20261101-100000"]


def test_delete_for_good_removes_only_that_recording(sessions: Path) -> None:
    for name in ("20261101-100000", "20261102-100000", "20261103-100000"):
        _session(sessions, name)
    rt.move_to_trash(sessions, "20261101-100000", now=NOW)
    rt.move_to_trash(sessions, "20261102-100000", now=NOW)
    rt.delete_from_trash(sessions, "20261101-100000")
    assert [row["id"] for row in rt.list_trash(sessions)] == ["20261102-100000"]
    assert _ids(sessions) == ["20261103-100000"]


def test_delete_for_good_refuses_a_recording_that_is_not_in_the_trash(sessions: Path) -> None:
    _session(sessions, "20261101-100000")
    with pytest.raises(rt.RecordingNotFoundError):
        rt.delete_from_trash(sessions, "20261101-100000")
    assert _ids(sessions) == ["20261101-100000"]


def test_purge_removes_only_items_older_than_30_days(sessions: Path) -> None:
    for name in ("20261001-100000", "20261002-100000", "20261003-100000"):
        _session(sessions, name)
    rt.move_to_trash(sessions, "20261001-100000", now=NOW - dt.timedelta(days=31))
    rt.move_to_trash(sessions, "20261002-100000", now=NOW - dt.timedelta(days=29))
    assert rt.purge_expired_trash(sessions, now=NOW, dry_run=True) == 1
    assert len(rt.list_trash(sessions)) == 2
    assert rt.purge_expired_trash(sessions, now=NOW) == 1
    assert [row["id"] for row in rt.list_trash(sessions)] == ["20261002-100000"]
    assert _ids(sessions) == ["20261003-100000"]


@pytest.mark.parametrize("content", [None, "", "not a date"])
def test_purge_keeps_an_item_without_a_readable_deletion_time(sessions: Path, content: str | None, monkeypatch) -> None:
    monkeypatch.setenv("DATA_RETENTION_DAYS", "1")
    _session(sessions, "20261001-100000")
    rt.move_to_trash(sessions, "20261001-100000", now=NOW - dt.timedelta(days=90))
    marker = sessions / ".trash" / "20261001-100000" / rt.TRASHED_MARKER
    if content is None:
        marker.unlink()
    else:
        marker.write_text(content)
    assert rt.purge_expired_trash(sessions, now=NOW) == 0
    assert (sessions / ".trash" / "20261001-100000").is_dir()


def test_the_retention_sweep_empties_the_expired_trash(sessions: Path, tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("DATA_RETENTION_DAYS", raising=False)
    _session(sessions, "20250101-100000")
    rt.move_to_trash(sessions, "20250101-100000", now=dt.datetime(2025, 1, 2, tzinfo=dt.UTC))
    totals = run_retention_sweep(
        sessions_dir=sessions,
        reports_dir=tmp_path / "reports",
        db_path=tmp_path / "none.db",
        uploads_dir=tmp_path / "clients",
    )
    assert totals == {"trash_sessions": 1}
    assert rt.list_trash(sessions) == []


@pytest.mark.parametrize("bad_id", ["../outside", "/etc", "a/b", "..", ".trash", "", None])
def test_traversal_ids_are_refused(sessions: Path, bad_id) -> None:
    _session(sessions, "20261101-100000")
    for action in (rt.move_to_trash, rt.restore_from_trash, rt.delete_from_trash):
        with pytest.raises(InvalidRecordingIdError):
            action(sessions, bad_id)
    assert _ids(sessions) == ["20261101-100000"]


def test_a_symlinked_id_is_refused_and_its_target_survives(sessions: Path, tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("keep")
    os.symlink(outside, sessions / "20261101-100000")
    with pytest.raises(rt.RecordingNotFoundError):
        rt.move_to_trash(sessions, "20261101-100000")
    (sessions / ".trash").mkdir()
    os.symlink(outside, sessions / ".trash" / "20261102-100000")
    for action in (rt.restore_from_trash, rt.delete_from_trash):
        with pytest.raises(rt.RecordingNotFoundError):
            action(sessions, "20261102-100000")
    assert rt.purge_expired_trash(sessions, now=NOW + dt.timedelta(days=999)) == 0
    assert (outside / "keep.txt").read_text() == "keep"


def test_a_symlinked_trash_dir_is_refused(sessions: Path, tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    os.symlink(outside, sessions / ".trash")
    _session(sessions, "20261101-100000")
    with pytest.raises(rt.RecordingLibraryError):
        rt.move_to_trash(sessions, "20261101-100000")
    assert list(outside.iterdir()) == []
    assert rt.list_trash(sessions) == []
    assert rt.purge_expired_trash(sessions, now=NOW) == 0


@pytest.mark.parametrize("marker", [".recording", ".transcribe-pending"])
@pytest.mark.parametrize("name", ["20261101-100000", "live-coach-1"])
def test_a_recording_in_progress_cannot_be_deleted(sessions: Path, marker: str, name: str) -> None:
    path = _session(sessions, name, marker)
    with pytest.raises(rt.RecordingBusyError):
        rt.move_to_trash(sessions, name)
    assert path.is_dir()
    assert not (sessions / ".trash").exists() or rt.list_trash(sessions) == []
    assert not (path / rt.TRASHED_MARKER).exists()


def test_the_trash_refuses_an_id_it_already_holds(sessions: Path) -> None:
    _session(sessions, "20261101-100000")
    rt.move_to_trash(sessions, "20261101-100000", now=NOW)
    _session(sessions, "20261101-100000")
    with pytest.raises(rt.RecordingConflictError):
        rt.move_to_trash(sessions, "20261101-100000")
    assert (sessions / "20261101-100000" / "transcript.md").is_file()


def test_the_deletion_marker_is_private_and_leaves_no_temp_file(sessions: Path) -> None:
    _session(sessions, "20261101-100000")
    rt.move_to_trash(sessions, "20261101-100000", now=NOW)
    entry = sessions / ".trash" / "20261101-100000"
    assert (entry / rt.TRASHED_MARKER).stat().st_mode & 0o777 == 0o600
    assert not [p for p in entry.iterdir() if p.name.endswith(".tmp")]


def test_a_failed_move_leaves_the_recording_in_place_without_a_marker(sessions: Path, monkeypatch) -> None:
    _session(sessions, "20261101-100000")

    def boom(*_args):
        raise OSError("disk")

    monkeypatch.setattr(rt.os, "rename", boom)
    with pytest.raises(OSError):
        rt.move_to_trash(sessions, "20261101-100000")
    assert (sessions / "20261101-100000").is_dir()
    assert not (sessions / "20261101-100000" / rt.TRASHED_MARKER).exists()


def test_a_future_deletion_marker_is_clamped_to_now(sessions: Path) -> None:
    _session(sessions, "20261101-100000")
    rt.move_to_trash(sessions, "20261101-100000", now=NOW + dt.timedelta(days=400))
    assert rt.purge_expired_trash(sessions, now=NOW + dt.timedelta(days=10)) == 0
    assert rt.list_trash(sessions)[0]["trashed_at"] == (NOW + dt.timedelta(days=10)).isoformat()
    assert rt.purge_expired_trash(sessions, now=NOW + dt.timedelta(days=41)) == 1


@pytest.mark.parametrize("name", ["live-coach-1", "3f2b8c1e-9a44-4d1b-8e0a-5c6d7e8f9a0b"])
def test_legacy_trash_and_restore(sessions: Path, name: str) -> None:
    path = _session(sessions, name)
    assert session_summary(path, None, "en")["deletable"] is True
    rt.move_to_trash(sessions, name)
    rt.restore_from_trash(sessions, name)
    assert (path / "transcript.md").is_file()


def test_a_stale_recording_marker_with_a_dead_owner_can_be_deleted(sessions: Path) -> None:
    import json
    import subprocess
    import sys

    child = subprocess.Popen([sys.executable, "-c", "pass"])
    child.wait()
    path = _session(sessions, "20261101-100000")
    (path / ".recording").write_text(json.dumps({"pid": child.pid, "started_at": "x"}))
    rt.move_to_trash(sessions, "20261101-100000", now=NOW)
    assert [row["id"] for row in rt.list_trash(sessions)] == ["20261101-100000"]


def test_a_recording_marker_owned_by_this_process_stays_busy(sessions: Path) -> None:
    import json

    path = _session(sessions, "20261101-100000")
    (path / ".recording").write_text(json.dumps({"pid": os.getpid(), "started_at": "x"}))
    with pytest.raises(rt.RecordingBusyError):
        rt.move_to_trash(sessions, "20261101-100000")


def test_the_sweep_does_not_delete_a_recording_restored_and_trashed_again_after_its_listing(
    sessions: Path, monkeypatch
) -> None:
    _session(sessions, "20261001-100000")
    rt.move_to_trash(sessions, "20261001-100000", now=NOW - dt.timedelta(days=31))
    real_iterdir = Path.iterdir

    def iterdir_then_interleave(self: Path):
        entries = list(real_iterdir(self))
        if self.name == rt.TRASH_DIR_NAME:
            monkeypatch.setattr(Path, "iterdir", real_iterdir)
            rt.restore_from_trash(sessions, "20261001-100000")
            rt.move_to_trash(sessions, "20261001-100000", now=NOW)
        return iter(entries)

    monkeypatch.setattr(Path, "iterdir", iterdir_then_interleave)
    assert rt.purge_expired_trash(sessions, now=NOW) == 0
    assert [row["id"] for row in rt.list_trash(sessions)] == ["20261001-100000"]


def test_one_item_that_cannot_be_removed_does_not_stop_the_sweep(sessions: Path, monkeypatch, caplog) -> None:
    for name in ("20261001-100000", "20261002-100000"):
        _session(sessions, name)
        rt.move_to_trash(sessions, name, now=NOW - dt.timedelta(days=31))
    real_rmtree = shutil.rmtree

    def stuck_first(path, *args, **kwargs):
        if Path(path).name == "20261001-100000":
            raise PermissionError("stuck")
        real_rmtree(path, *args, **kwargs)

    monkeypatch.setattr(shutil, "rmtree", stuck_first)
    assert rt.purge_expired_trash(sessions, now=NOW) == 1
    assert [row["id"] for row in rt.list_trash(sessions)] == ["20261001-100000"]
    assert "20261001-100000" in caplog.text


def test_a_huge_owner_pid_counts_as_alive(monkeypatch) -> None:
    from oncue.core import recording_library as lib

    def overflow(pid: int, sig: int) -> None:
        raise OverflowError("pid too large")

    monkeypatch.setattr(lib.os, "kill", overflow)
    assert lib._pid_alive(10**30) is True


def test_on_windows_a_foreign_pid_stays_busy_without_probing(monkeypatch) -> None:
    from oncue.core import recording_library as lib

    def must_not_probe(pid: int, sig: int) -> None:
        raise AssertionError("os.kill must not be called on Windows")

    monkeypatch.setattr(lib.sys, "platform", "win32")
    monkeypatch.setattr(lib.os, "kill", must_not_probe)
    assert lib._pid_alive(12345) is True


def test_a_suffixed_recording_id_goes_to_the_trash_and_back(sessions: Path) -> None:
    _session(sessions, "20261101-100000-k3m7qz")
    rt.move_to_trash(sessions, "20261101-100000-k3m7qz", now=NOW)
    assert [row["id"] for row in rt.list_trash(sessions)] == ["20261101-100000-k3m7qz"]
    assert rt.list_trash(sessions)[0]["date"] == "2026-11-01"
    with pytest.raises(rt.RecordingNotFoundError):
        rt.move_to_trash(sessions, "20261101-100000-K3M9QZ", now=NOW)


@pytest.mark.parametrize("suffix", ["", "-k3m7qz"])
@pytest.mark.parametrize("global_days,client_days,deadline_days", [
    (7, None, 7), (90, None, 33), (0, None, 33), (2, 0, 33),
    (90, 7, 7), (0, 7, 7), (2, 90, 33), (7, "absent", 7), (7, "unset", 7),
])
def test_trash_uses_earliest_deadline(
    sessions, retention_paths, monkeypatch, suffix, global_days, client_days, deadline_days,
) -> None:
    monkeypatch.setenv("DATA_RETENTION_DAYS", str(global_days))
    name = "20261001-100000" + suffix
    original = _session(sessions, name)
    transcript = (original / "transcript.md").read_bytes()
    if client_days is not None:
        db, clients = retention_paths
        store = SessionStore(db)
        store.create_session(name, client_slug="example")
        store.create_session(name + "-other", client_slug="other")
        (clients / "example").mkdir(parents=True)
        if client_days != "absent":
            config = "bedrijf: Example\n"
            if client_days != "unset":
                config += f"bewaren_dagen: {client_days}\n"
            (clients / "example" / "klant.yaml").write_text(config)
    started = dt.datetime(2026, 10, 1, 10).astimezone(dt.UTC)
    rt.move_to_trash(sessions, name, now=started + dt.timedelta(days=3))
    entry = sessions / ".trash" / name
    deadline = started + dt.timedelta(days=deadline_days)
    marker = (entry / rt.TRASHED_MARKER).read_bytes()
    assert rt.purge_expired_trash(sessions, now=deadline - dt.timedelta(seconds=1)) == 0
    assert rt.purge_expired_trash(sessions, now=deadline, dry_run=True) == 1
    assert (entry / "transcript.md").read_bytes() == transcript
    assert (entry / rt.TRASHED_MARKER).read_bytes() == marker
    assert rt.purge_expired_trash(sessions, now=deadline) == 1
    assert not entry.exists()


@pytest.mark.parametrize("metadata", [{}, {"started_at": None}, {"started_at": "bad"}, {"started_at": []}])
def test_unreadable_start_uses_thirty_days(sessions, monkeypatch, metadata, caplog) -> None:
    monkeypatch.setenv("DATA_RETENTION_DAYS", "1")
    name = "20261301-100000"
    original = _session(sessions, name)
    (original / "metadata.json").write_text(json.dumps(metadata))
    rt.move_to_trash(sessions, name, now=NOW)
    entry = sessions / ".trash" / name
    os.utime(entry, (1, 1))  # An old display fallback is not evidence of an expired recording.
    with pytest.raises(ValueError, match="start time"):
        started_at(entry, None, allow_mtime=False)
    deadline = NOW + dt.timedelta(days=30)
    assert rt.purge_expired_trash(sessions, now=deadline - dt.timedelta(seconds=1)) == 0
    assert "start time" in caplog.text
    assert rt.purge_expired_trash(sessions, now=deadline) == 1


def test_restore_one_second_before_retention_deadline(sessions, monkeypatch) -> None:
    monkeypatch.setenv("DATA_RETENTION_DAYS", "7")
    original = _session(sessions, "20261001-100000")
    contents = {p.name: p.read_bytes() for p in original.iterdir()}
    started = dt.datetime(2026, 10, 1, 10).astimezone(dt.UTC)
    rt.move_to_trash(sessions, original.name, now=started + dt.timedelta(days=3))
    assert rt.purge_expired_trash(sessions, now=started + dt.timedelta(days=7, seconds=-1)) == 0
    rt.restore_from_trash(sessions, original.name)
    assert {p.name: p.read_bytes() for p in original.iterdir()} == contents


def test_sweep_reads_client_policy_before_deleting_session_link(sessions, tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("DATA_RETENTION_DAYS", "90")
    db, clients = tmp_path / "explicit.db", tmp_path / "explicit-clients"
    name = "20261001-100000"
    SessionStore(db).create_session(name, client_slug="example")
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE sessions SET start_ts = 1 WHERE id = ?", (name,))
    (clients / "example").mkdir(parents=True)
    (clients / "example" / "klant.yaml").write_text("bedrijf: Example\nbewaren_dagen: 7\n")
    _session(sessions, name)
    rt.move_to_trash(sessions, name, now=NOW - dt.timedelta(days=1))
    totals = run_retention_sweep(
        now=NOW, sessions_dir=sessions, db_path=db, uploads_dir=clients,
        reports_dir=tmp_path / "reports", audit_dir=tmp_path / "audit", case_db_path=tmp_path / "cases.db",
    )
    assert totals["trash_sessions"] == 1
    assert not (sessions / ".trash" / name).exists()


@pytest.mark.parametrize("problem", [
    "database", "schema", "config", "yaml", "encoding", "read", "..", "/outside", "symlink",
])
def test_unreadable_policy_never_shortens_trash_lifetime(
    sessions, retention_paths, monkeypatch, caplog, problem,
) -> None:
    monkeypatch.setenv("DATA_RETENTION_DAYS", "1")
    db, clients = retention_paths
    name = "20261001-100000"
    slug = problem if problem in ("..", "/outside") else "example"
    SessionStore(db).create_session(name, client_slug=slug)
    client_dir = clients / "example"
    client_dir.mkdir(parents=True)
    config = client_dir / "klant.yaml"
    config.write_text("bedrijf: Example\nbewaren_dagen: 0\n")
    if problem == "database":
        db.write_bytes(b"corrupt database")
    elif problem == "schema":
        with sqlite3.connect(db) as conn:
            conn.execute("DROP TABLE sessions")
    elif problem in ("config", "yaml"):
        config.write_text("bewaren_dagen: unknown\n" if problem == "config" else "broken: [")
    elif problem == "encoding":
        config.write_bytes(b"\xff")
    elif problem == "read":
        real_read = Path.read_text

        def denied(path, *args, **kwargs):
            if path == config:
                raise PermissionError("client policy unreadable")
            return real_read(path, *args, **kwargs)

        monkeypatch.setattr(Path, "read_text", denied)
    elif problem == "symlink":
        client_dir.rename(clients / "target")
        client_dir.symlink_to(clients / "target", target_is_directory=True)
    _session(sessions, name)
    rt.move_to_trash(sessions, name, now=NOW)
    with pytest.raises(OSError):
        retention.resolve_recording_retention_days(name, db_path=db, klanten_root=clients)
    assert rt.purge_expired_trash(sessions, now=NOW) == 0
    assert (sessions / ".trash" / name).is_dir()
    assert "could not purge" in caplog.text
    assert rt.purge_expired_trash(sessions, now=NOW + dt.timedelta(days=30)) == (
        0 if problem in ("database", "schema", "..", "/outside", "symlink") else 1
    )


def test_start_read_failure_keeps_thirty_day_limit(sessions, monkeypatch, caplog) -> None:
    monkeypatch.setenv("DATA_RETENTION_DAYS", "1")
    original = _session(sessions, "20261301-100000")
    rt.move_to_trash(sessions, original.name, now=NOW)
    real_read = Path.read_text

    def denied(path, *args, **kwargs):
        if path.name == "metadata.json":
            raise PermissionError("start unreadable")
        return real_read(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", denied)
    assert rt.purge_expired_trash(sessions, now=NOW + dt.timedelta(days=29)) == 0
    assert "start time" in caplog.text and "start unreadable" in caplog.text
    assert rt.purge_expired_trash(sessions, now=NOW + dt.timedelta(days=30)) == 1


@pytest.mark.parametrize("registered", [False, True])
def test_no_client_link_uses_global_policy(retention_paths, monkeypatch, registered) -> None:
    monkeypatch.setenv("DATA_RETENTION_DAYS", "7")
    db, clients = retention_paths
    store = SessionStore(db)
    store.create_session("20261001-100000-other", client_slug="other")
    if registered:
        store.create_session("20261001-100000")
    assert retention.resolve_recording_retention_days("20261001-100000", db_path=db, klanten_root=clients) == 7


@pytest.mark.parametrize("name", ["legacy-session", "20261101-100000"])
@pytest.mark.parametrize("expiry", [False, True])
@pytest.mark.parametrize("failure", [None, "database", "case", "manifest", "reports", "supabase", "audit", "loader"])
def test_legacy_erasure_and_retry(sessions, retention_paths, tmp_path, monkeypatch, caplog, expiry, failure, name):
    from oncue.core.session_store import DetectionRecord
    db, clients = retention_paths
    store = SessionStore(db)
    store.create_session(name, client_slug="example")
    store.append_detection(DetectionRecord(name, 1, "pain_point", None, 0.9, "cost"))
    store.create_session("prefix_" + name)
    original = _session(sessions, name)
    (original / "metadata.json").write_text(json.dumps({"started_at": (NOW - dt.timedelta(days=8)).isoformat()}))
    client = clients / "example"
    client.mkdir(parents=True)
    (client / "klant.yaml").write_text("bedrijf: Example\nbewaren_dagen: 7\n")
    upload = client / "upload.txt"
    upload.write_text("context")
    (original / "context_docs.json").write_text(json.dumps({"paths": [str(upload)]}))
    reports = tmp_path / "reports"
    reports.mkdir()
    report = reports / f"2026-11-01T10-00-00_{name}_report.json"
    report.write_text(json.dumps({"session_id": name}))
    other = reports / f"2026-11-01T10-00-00_prefix_{name}_report.json"
    other.write_text(json.dumps({"session_id": "prefix_" + name}))
    case = tmp_path / "cases.db"
    with sqlite3.connect(case) as conn:
        conn.execute("CREATE TABLE call_sessions (id TEXT PRIMARY KEY)")
        conn.execute("INSERT INTO call_sessions VALUES (?)", (name,))
    paths = {"db_path": db, "klanten_root": clients, "case_db_path": case, "audit_dir": tmp_path / "audit"}
    rt.move_to_trash(sessions, name, now=NOW - dt.timedelta(days=1))
    entry = sessions / ".trash" / name
    damaged = {"database": db, "case": case, "manifest": entry / "context_docs.json"}.get(failure)
    if damaged:
        saved = damaged.read_bytes()
        damaged.write_bytes(b"corrupt")
    if failure == "reports":
        reports.rename(tmp_path / "report-target")
        reports.symlink_to(tmp_path / "report-target", target_is_directory=True)
    loader = retention._load_purge_session
    if failure == "loader":
        monkeypatch.setattr(retention, "_load_purge_session", lambda: None)
    if failure == "audit":
        (tmp_path / "audit" / "blocked.ndjson").mkdir(parents=True)
    if failure == "supabase":
        monkeypatch.setenv("AUDIT_BACKEND", "supabase")
    if failure:
        with pytest.raises(OSError):
            rt.delete_from_trash(sessions, name, **paths)
        assert rt.purge_expired_trash(sessions, now=NOW, **paths) == 0
        run_retention_sweep(now=NOW, sessions_dir=sessions, db_path=db, uploads_dir=clients,
                            reports_dir=reports, case_db_path=case, audit_dir=tmp_path / "audit")
        assert entry.is_dir() and "could not" in caplog.text
        if failure == "audit":
            (tmp_path / "audit" / "blocked.ndjson").rename(tmp_path / "blocked")
        if damaged:
            damaged.write_bytes(saved)
        if failure == "reports":
            reports.unlink()
            (tmp_path / "report-target").rename(reports)
        monkeypatch.setattr(retention, "_load_purge_session", loader)
        monkeypatch.setenv("AUDIT_BACKEND", "ndjson")
    if expiry:
        assert rt.purge_expired_trash(sessions, now=NOW, **paths) == 1
    else:
        rt.delete_from_trash(sessions, name, **paths)
    assert not entry.exists() and not report.exists() and not upload.exists()
    assert other.is_file()
    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT id FROM sessions").fetchall() == [("prefix_" + name,)]
        assert conn.execute("SELECT COUNT(*) FROM detections").fetchone()[0] == 0
    with sqlite3.connect(case) as conn:
        assert conn.execute("SELECT COUNT(*) FROM call_sessions").fetchone()[0] == 0


def test_trashed_sessions_skip_every_ordinary_retention_pass(sessions, retention_paths, tmp_path) -> None:
    db, clients, later = *retention_paths, dt.datetime.now(dt.UTC) + dt.timedelta(days=2)
    for name, slug in (("legacy-session", "example"), ("20200101-100000", "other")):
        SessionStore(db).create_session(name, client_slug=slug)
        rt.move_to_trash(sessions, _session(sessions, name).name, now=later)
    (clients / "example").mkdir(parents=True)
    (clients / "example" / "klant.yaml").write_text("bedrijf: Example\nbewaren_dagen: 1\n")
    purge = retention._load_purge_before_date()
    case_db = tmp_path / "cases.db"
    paths = {
        "db_path": db, "data_dir": sessions, "uploads_dir": clients,
        "audit_dir": tmp_path / "audit", "case_db_path": case_db,
    }
    run_retention_sweep(now=later, sessions_dir=sessions, db_path=db, uploads_dir=clients, case_db_path=case_db)
    assert purge(later, dry_run=False, trash_now=later, **paths)["sessions"] == 0
    assert SessionStore(db).get_client_slug("20200101-100000") == "other"
    rt.restore_from_trash(sessions, "legacy-session")
    assert purge(later, dry_run=False, trash_now=later + dt.timedelta(days=31), **paths)["trash_sessions"] == 1
    assert SessionStore(db).get_client_slug("20200101-100000") is None and not any((sessions / ".trash").iterdir())
    (tmp_path / ".trash").write_text("not a directory")
    pytest.raises(OSError, purge, later, dry_run=False, **{**paths, "data_dir": tmp_path})


def test_trashed_ids_refuses_a_symlinked_trash(sessions: Path, tmp_path: Path) -> None:
    real = tmp_path / "elsewhere"
    real.mkdir()
    (sessions / ".trash").symlink_to(real, target_is_directory=True)
    with pytest.raises(OSError, match="symlinked trash"):
        rt.trashed_ids(sessions)


def test_purge_expired_trash_reports_the_failed_entry(sessions: Path) -> None:
    _session(sessions, "20261101-100000")
    rt.move_to_trash(sessions, "20261101-100000", now=NOW)
    (sessions / ".trash" / "20261101-100000" / "context_docs.json").write_text("corrupt")
    failed: list[str] = []
    assert rt.purge_expired_trash(sessions, now=NOW + dt.timedelta(days=31), failed=failed) == 0
    assert failed == ["20261101-100000"]
    assert (sessions / ".trash" / "20261101-100000").is_dir()
