"""Startup retention sweep (#13) — app-level enforcement of DATA_RETENTION_DAYS.

Covers: deletes only data older than the cutoff, no-op + single WARNING when
retention is disabled while old data exists, silence when disabled and empty, and
that the sweep never raises (so it can never block call start).
"""

from __future__ import annotations

import logging
import sqlite3
import sys
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from oncue.core import retention
from oncue.core.recording_library import PENDING_MARKER, RECORDING_MARKER
from oncue.core.session_store import SessionStore
from oncue.notetaker import recovery
from oncue.server.app import create_app
from oncue.server.state import reset_state_for_tests
from oncue.websocket import hub


def _seed_session(db_path: Path, session_id: str, start_ts: float) -> None:
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(
            "INSERT INTO sessions (id, start_ts, end_ts, profile, transcript_path) "
            "VALUES (?, ?, ?, ?, ?)",
            (session_id, start_ts, start_ts + 1.0, "sales", None),
        )
        conn.commit()
    finally:
        conn.close()


def _make_dirs(tmp_path: Path) -> dict[str, Path]:
    paths = {
        "db_path": tmp_path / "sessions.db",
        "reports_dir": tmp_path / "reports",
        "sessions_dir": tmp_path / "sessions",
        "audit_dir": tmp_path / "audit",
        "uploads_dir": tmp_path / "uploads",
        "case_db_path": tmp_path / "cases.db",
    }
    for key in ("reports_dir", "sessions_dir", "audit_dir", "uploads_dir"):
        paths[key].mkdir()
    return paths


def test_startup_sweep_deletes_only_files_older_than_cutoff(tmp_path, monkeypatch) -> None:
    paths = _make_dirs(tmp_path)
    SessionStore(paths["db_path"])  # initialise schema

    now = datetime.now(UTC)
    old_ts = (now - timedelta(days=100)).timestamp()
    new_ts = (now - timedelta(days=1)).timestamp()
    _seed_session(paths["db_path"], "old-sess", old_ts)
    _seed_session(paths["db_path"], "new-sess", new_ts)

    old_report = paths["reports_dir"] / "20260101_old-sess_report.json"
    new_report = paths["reports_dir"] / "20260101_new-sess_report.json"
    old_report.write_text("{}", encoding="utf-8")
    new_report.write_text("{}", encoding="utf-8")
    old_tx = paths["sessions_dir"] / "old-sess.json"
    new_tx = paths["sessions_dir"] / "new-sess.json"
    old_tx.write_text("{}", encoding="utf-8")
    new_tx.write_text("{}", encoding="utf-8")

    monkeypatch.setenv("DATA_RETENTION_DAYS", "30")
    totals = retention.run_retention_sweep(now=now, **paths)

    assert totals is not None
    assert totals["sessions"] == 1  # only the old session purged
    assert not old_report.exists()
    assert not old_tx.exists()
    assert new_report.exists()
    assert new_tx.exists()


def test_sweep_noop_and_warns_when_disabled_with_old_data(
    tmp_path, monkeypatch, caplog
) -> None:
    monkeypatch.delenv("DATA_RETENTION_DAYS", raising=False)
    sessions_dir = tmp_path / "sessions"
    reports_dir = tmp_path / "reports"
    sessions_dir.mkdir()
    reports_dir.mkdir()
    (sessions_dir / "leftover.json").write_text("{}", encoding="utf-8")

    with caplog.at_level(logging.WARNING):
        result = retention.run_retention_sweep(
            reports_dir=reports_dir, sessions_dir=sessions_dir
        )

    assert result is None  # disabled → no purge ran
    assert "retention is disabled" in caplog.text.lower()


def test_sweep_silent_when_disabled_and_empty(tmp_path, monkeypatch, caplog) -> None:
    monkeypatch.delenv("DATA_RETENTION_DAYS", raising=False)
    sessions_dir = tmp_path / "sessions"
    reports_dir = tmp_path / "reports"
    sessions_dir.mkdir()
    reports_dir.mkdir()

    with caplog.at_level(logging.WARNING):
        result = retention.run_retention_sweep(
            reports_dir=reports_dir, sessions_dir=sessions_dir
        )

    assert result is None
    assert "retention is disabled" not in caplog.text.lower()


def test_sweep_never_raises_on_purge_error(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("DATA_RETENTION_DAYS", "30")

    def _boom(*_args, **_kwargs):
        raise RuntimeError("simulated purge failure")

    monkeypatch.setattr(retention, "_load_purge_before_date", lambda: _boom)

    # Must degrade to None, never propagate — the sweep can never block call start.
    result = retention.run_retention_sweep(
        reports_dir=tmp_path / "reports", sessions_dir=tmp_path / "sessions"
    )
    assert result is None


@pytest.fixture()
def server(tmp_path, monkeypatch, real_startup_sweep):
    """The one server's app on a synthetic sessions folder, with the real sweep on temporary paths."""
    db = real_startup_sweep
    SessionStore(db)
    monkeypatch.setattr(hub, "start_pro_license_heartbeat", lambda: SimpleNamespace(stop=lambda: None))
    monkeypatch.setattr(recovery, "recover_sessions", lambda *args: None)  # no transcription in this test
    monkeypatch.setenv("AUTOSTART_MONITOR_ENABLED", "false")
    monkeypatch.delenv("DATA_RETENTION_DAYS", raising=False)
    reset_state_for_tests()
    app = create_app()
    sessions = app.state.runtime.sessions_dir = tmp_path / "data" / "sessions"
    sessions.mkdir(parents=True)
    yield TestClient(app, base_url="http://127.0.0.1:8760", client=("127.0.0.1", 50000)), sessions, db
    reset_state_for_tests()


def _folder(sessions: Path, days_ago: float, marker: str | None = None) -> Path:
    name = (datetime.now() - timedelta(days=days_ago)).strftime("%Y%m%d-%H%M%S")
    folder = sessions / name
    folder.mkdir()
    (folder / "mic.wav").write_bytes(b"synthetic")
    if marker:
        (folder / marker).write_text("{}", encoding="utf-8")
    return folder


@pytest.mark.parametrize("days", ["1", None])
def test_server_start_removes_only_finished_expired_sessions(server, monkeypatch, days) -> None:
    client, sessions, db = server
    if days:
        monkeypatch.setenv("DATA_RETENTION_DAYS", days)
    old = _folder(sessions, 2)
    fresh = _folder(sessions, 0.01)
    waiting = _folder(sessions, 3, PENDING_MARKER)
    recording = _folder(sessions, 4, RECORDING_MARKER)
    # The Live coach registers a recording under its folder name: the markers must still protect it.
    registered = [_folder(sessions, 5, PENDING_MARKER), _folder(sessions, 6, RECORDING_MARKER)]
    for folder in registered:
        _seed_session(db, folder.name, (datetime.now(UTC) - timedelta(days=5)).timestamp())

    with client:
        pass

    assert old.exists() is (days is None)
    assert all((f / "mic.wav").exists() for f in (fresh, waiting, recording, *registered))


def test_server_start_still_expires_the_trash(server) -> None:
    client, sessions, _db = server
    entry = sessions / ".trash" / "20200101-000000"
    entry.mkdir(parents=True)
    (entry / ".trashed-at").write_text("2020-01-02T00:00:00+00:00", encoding="utf-8")

    with client:
        pass

    assert not entry.exists()


def test_the_first_page_does_not_wait_for_the_sweep(server, monkeypatch) -> None:
    client, sessions, _db = server
    release, seen = threading.Event(), []
    monkeypatch.setattr(retention, "run_startup_sweep", lambda d: seen.append((d, release.wait(timeout=10))))

    with client:
        assert client.get("/status").status_code == 200
        assert seen == []
        release.set()

    assert seen == [(sessions, True)]


def test_an_unreadable_sessions_folder_purges_nothing(tmp_path, monkeypatch) -> None:
    paths = _make_dirs(tmp_path)
    SessionStore(paths["db_path"])
    _seed_session(paths["db_path"], "old-sess", 1.0)
    monkeypatch.setenv("DATA_RETENTION_DAYS", "1")

    def _denied(_sessions):
        raise PermissionError("synthetic")

    eraser = sys.modules[retention._load_purge_before_date().__module__]
    monkeypatch.setattr(retention, "unfinished_ids", _denied)
    monkeypatch.setattr(eraser, "unfinished_ids", _denied)

    assert retention.run_retention_sweep(**paths) is None
    with sqlite3.connect(paths["db_path"]) as conn:
        assert conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] == 1


def test_a_failing_startup_sweep_is_logged(real_startup_sweep, tmp_path, monkeypatch, caplog) -> None:
    def _boom(**_kwargs):
        raise OSError("synthetic")

    monkeypatch.setattr(retention, "run_retention_sweep", _boom)
    retention.run_startup_sweep(tmp_path)
    assert "Retention sweep at startup failed" in caplog.text
