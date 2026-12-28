"""Trash for library sessions: delete, restore, delete for good, expire.

A deleted recording is renamed (atomically, inside the sessions dir) from
``<sessions>/<id>`` to ``<sessions>/.trash/<id>`` after a ``.trashed-at`` marker
with the deletion time was written into it. ``.trash`` is not a valid session id,
so the library listing, search and the retention sweep never see it. The expiry
(:func:`purge_expired_trash`) is called from ``run_retention_sweep``, the one
retention route; there is no separate sweeper.

Trash expires at the earlier of 30 days after deletion and the recording's
start plus its client's retention days (otherwise global DATA_RETENTION_DAYS).
Zero days or an unreadable start means only the 30-day trash limit applies.

Ids are validated like ``recording_library`` does: a plain id, never a symlink,
never a resolve that leaves the directory it is looked up in.
"""

from __future__ import annotations

import datetime as _dt
import logging
import os
import tempfile
import threading
from pathlib import Path
from typing import Any

from oncue.core.recording_library import (
    PENDING_MARKER,
    RECORDING_MARKER,
    SESSION_ID_RE,
    InvalidRecordingIdError,
    RecordingBusyError,
    RecordingLibraryError,
    RecordingNotFoundError,
    is_busy,
    read_metadata,
    reports_index,
    resolve_session_dir,
    started_at,
)

logger = logging.getLogger(__name__)

TRASH_DIR_NAME = ".trash"
TRASHED_MARKER = ".trashed-at"
TRASH_RETENTION_DAYS = 30

# Held around every trash transition and the sweep's check-and-delete: the sweep runs in request threads next to
# restore/move/delete. In-process only: one route runs at a time (the launcher switches), so no cross-process lock.
_trash_lock = threading.Lock()


class RecordingConflictError(RecordingLibraryError):
    """A recording with that id already exists at the destination."""


class NotTrashableError(RecordingLibraryError):
    """Compatibility error for older callers; every valid library id is now supported."""


def _trash_dir(sessions: Path) -> Path:
    return Path(sessions).resolve() / TRASH_DIR_NAME


def _real_trash_dir(sessions: Path) -> Path | None:
    """The trash dir when it exists as a real directory (not a symlink), else None."""
    trash = _trash_dir(sessions)
    if trash.is_symlink() or not trash.is_dir():
        return None
    return trash


def trashed_ids(sessions: Path) -> set[str]:
    """Ids in the trash; only the trash sweep decides about these. Unreadable or a symlinked trash raises OSError,
    so the ordinary passes never run over entries they cannot classify."""
    trash = _trash_dir(sessions)
    if trash.is_symlink():
        raise OSError(f"refusing symlinked trash dir: {trash}")
    return {entry.name for entry in trash.iterdir()} if os.path.lexists(trash) else set()


def unfinished_ids(sessions: Path) -> set[str]:
    """Ids still recording or waiting for transcription, which retention never removes. A folder or marker
    that cannot be read raises OSError: unknown is not finished."""
    found: set[str] = set()
    for entry in Path(sessions).iterdir() if os.path.lexists(sessions) else ():
        for marker in (RECORDING_MARKER, PENDING_MARKER):
            try:
                (entry / marker).lstat()
            except (FileNotFoundError, NotADirectoryError):
                continue
            found.add(entry.name)
    return found


def _trashed_at(entry: Path) -> _dt.datetime | None:
    """The deletion time from the marker; None when it is missing or unreadable."""
    marker = entry / TRASHED_MARKER
    if marker.is_symlink():
        return None
    try:
        return _dt.datetime.fromisoformat(marker.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None


def _write_marker(directory: Path, when: _dt.datetime) -> None:
    """Write the deletion time: exclusive 0600 temp file in the directory, then an atomic replace."""
    fd, tmp_name = tempfile.mkstemp(dir=directory, prefix=f"{TRASHED_MARKER}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(when.isoformat())
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, directory / TRASHED_MARKER)
    except BaseException:
        Path(tmp_name).unlink(missing_ok=True)
        raise


def _resolve_trash_entry(session_id: str | None, sessions: Path) -> Path:
    if not session_id or not SESSION_ID_RE.fullmatch(session_id):
        raise InvalidRecordingIdError("invalid recording id")
    trash = _real_trash_dir(sessions)
    entry = resolve_session_dir(session_id, trash) if trash is not None else None
    if entry is None:
        raise RecordingNotFoundError(f"recording not found in the trash: {session_id}")
    return entry


def move_to_trash(sessions: Path, session_id: str | None, now: _dt.datetime | None = None) -> None:
    """Move one recording to the trash.

    Raises ``InvalidRecordingIdError`` for a malformed id, ``RecordingNotFoundError`` for an unknown or symlinked one,
    ``RecordingBusyError`` while it is recording
    (a live owner) or waiting for transcription, and
    ``RecordingConflictError`` when the trash already holds that id.
    """
    with _trash_lock:
        _move_to_trash(sessions, session_id, now)


def _move_to_trash(sessions: Path, session_id: str | None, now: _dt.datetime | None) -> None:
    if not session_id or not SESSION_ID_RE.fullmatch(session_id):
        raise InvalidRecordingIdError("invalid recording id")
    session_dir = resolve_session_dir(session_id, sessions)
    if session_dir is None:
        raise RecordingNotFoundError(f"recording not found: {session_id}")
    if is_busy(session_dir):
        raise RecordingBusyError(f"recording is in progress: {session_id}")
    trash = _trash_dir(sessions)
    if trash.is_symlink():
        raise RecordingLibraryError("refusing symlinked trash dir")
    trash.mkdir(exist_ok=True)
    destination = trash / session_dir.name
    if os.path.lexists(destination):
        raise RecordingConflictError(f"the trash already holds: {session_id}")
    _write_marker(session_dir, now or _dt.datetime.now(_dt.UTC))
    try:
        os.rename(session_dir, destination)
    except OSError:
        (session_dir / TRASHED_MARKER).unlink(missing_ok=True)
        raise


def restore_from_trash(sessions: Path, session_id: str | None) -> None:
    """Put a trashed recording back, intact. Raises ``RecordingConflictError`` if the id is taken."""
    with _trash_lock:
        _restore_from_trash(sessions, session_id)


def _restore_from_trash(sessions: Path, session_id: str | None) -> None:
    entry = _resolve_trash_entry(session_id, sessions)
    destination = Path(sessions).resolve() / entry.name
    if os.path.lexists(destination):
        raise RecordingConflictError(f"a recording with that id already exists: {session_id}")
    trashed = _trashed_at(entry)
    (entry / TRASHED_MARKER).unlink(missing_ok=True)
    try:
        os.rename(entry, destination)
    except OSError:
        _write_marker(entry, trashed or _dt.datetime.now(_dt.UTC))
        raise


def delete_from_trash(sessions: Path, session_id: str | None, **erase_paths: Path) -> None:
    """Erase the recording and linked stores; failures raise OSError and keep the trash entry."""
    with _trash_lock:
        _erase_entry(_resolve_trash_entry(session_id, sessions), **erase_paths)


def _erase_entry(entry: Path, *, db_path=None, klanten_root=None, **erase_paths: Path) -> None:
    from oncue.core import retention
    sessions = entry.parent.parent
    if os.path.lexists(sessions / entry.name) or is_busy(entry):
        raise OSError(f"conflicting or busy session: {entry.name}")
    try:
        purge = retention._load_purge_session()
        if purge is None:
            raise OSError("session eraser unavailable")
        report = reports_index(sessions, strict=True).get(entry.name)
        erase_paths.setdefault("reports_dir", report.parent if report else sessions.parent / "reports")
        purge(entry.name, dry_run=False, data_dir=sessions,
              db_path=db_path if db_path is not None else retention._DEFAULT_SESSION_DB,
              uploads_dir=klanten_root if klanten_root is not None else retention.context_docs.UPLOAD_ROOT,
              **erase_paths)
    except Exception as exc:
        logger.exception("Trash: could not erase linked data for %s; keeping entry for retry", entry.name)
        raise OSError(f"could not erase session {entry.name}") from exc


def list_trash(sessions: Path) -> list[dict[str, Any]]:
    """Trashed recordings, most recently deleted first."""
    trash = _real_trash_dir(sessions)
    rows: list[dict[str, Any]] = []
    for entry in trash.iterdir() if trash is not None else []:
        if entry.is_symlink() or not entry.is_dir() or not SESSION_ID_RE.fullmatch(entry.name):
            continue
        started = started_at(entry, None)
        title = str((read_metadata(entry) or {}).get("title") or "").strip()
        trashed = _trashed_at(entry)
        rows.append(
            {
                "id": entry.name,
                "title": title or started.strftime("%Y-%m-%d %H:%M"),
                "date": started.strftime("%Y-%m-%d"),
                "trashed_at": trashed.isoformat() if trashed else None,
            }
        )
    rows.sort(key=lambda row: (row["trashed_at"] or "", row["id"]), reverse=True)
    return rows


def purge_expired_trash(
    sessions: Path, *, now: _dt.datetime | None = None, dry_run: bool = False,
    db_path: Path | None = None, klanten_root: Path | None = None, failed: list[str] | None = None,
    **erase_paths: Path,
) -> int:
    """Delete at the earlier of the 30-day trash limit and the retention deadline; returns the count.

    The id of an entry whose purge fails is appended to ``failed`` (when given); it stays in the trash for the next run.

    An item without a readable deletion time is kept (and logged): it is never
    treated as expired.
    """
    trash = _real_trash_dir(sessions)
    if trash is None:
        return 0
    now = now or _dt.datetime.now(_dt.UTC)
    removed = 0
    for entry in sorted(trash.iterdir()):
        try:
            with _trash_lock:
                # The marker is read here, inside the lock, right before the delete: a restore plus a new trash
                # since the listing leaves a fresh marker, and that recording is not expired.
                if _purge_one(entry, now, dry_run, db_path, klanten_root, **erase_paths):
                    removed += 1
        except OSError:
            logger.exception("Trash: could not purge %s; continuing with the next item", entry.name)
            if failed is not None:
                failed.append(entry.name)
    return removed


def _purge_one(
    entry: Path, now: _dt.datetime, dry_run: bool, db_path: Path | None, klanten_root: Path | None, **erase_paths: Path,
) -> bool:
    """Check one item and delete it when expired; the caller holds ``_trash_lock``."""
    from oncue.core.retention import resolve_recording_retention_days

    if entry.is_symlink() or not entry.is_dir() or not SESSION_ID_RE.fullmatch(entry.name):
        return False
    trashed = _trashed_at(entry)
    if trashed is None:
        logger.warning("Trash: %s has no readable deletion time; keeping it", entry.name)
        return False
    if trashed.tzinfo is None:
        trashed = trashed.replace(tzinfo=_dt.UTC)
    if trashed > now:
        # A marker in the future (clock change) would keep the item forever: count from now instead.
        trashed = now
        if not dry_run:
            _write_marker(entry, now)
    if now < trashed + _dt.timedelta(days=TRASH_RETENTION_DAYS):
        try:
            started = started_at(entry, None, allow_mtime=False).astimezone(_dt.UTC)
        except (OSError, ValueError, OverflowError):
            logger.warning("Trash: %s has no readable start time; using the 30-day limit", entry.name)
            return False
        days = resolve_recording_retention_days(entry.name, db_path=db_path, klanten_root=klanten_root)
        if days == 0 or now < started + _dt.timedelta(days=days):
            return False
    if not dry_run:
        _erase_entry(entry, db_path=db_path, klanten_root=klanten_root, **erase_paths)
    logger.info("Trash: %s %s", "would remove" if dry_run else "removed", entry.name)
    return True
