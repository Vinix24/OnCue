"""Local recording folders, separate from client folders and recording contents.

One in-process lock covers every read-modify-write, as in recording_trash:
the one server owns these mutations. The versioned index lives beside .trash,
so moving a recording to trash and back never loses its assignment.
"""

from __future__ import annotations

import json
import logging
import os
import re
import tempfile
import threading
import unicodedata
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from oncue.core import recording_library as lib

logger = logging.getLogger(__name__)
STATE_NAME = ".folders.json"
FOLDER_ID_RE = re.compile(r"[0-9a-f]{32}")
_lock = threading.Lock()
_logged_errors: set[str] = set()


class InvalidFolderError(lib.RecordingLibraryError):
    """A folder name or id is malformed."""


class FolderNotFoundError(lib.RecordingLibraryError):
    """No folder has this valid id."""


class DuplicateFolderError(lib.RecordingLibraryError):
    """Another folder already has this name, case-insensitively."""


class FolderStorageError(lib.RecordingLibraryError):
    """The folder index cannot be read safely; it must not be overwritten."""


def _name(value: Any) -> str:
    if not isinstance(value, str) or any(c in "/\\" or unicodedata.category(c) in {"Cc", "Cf", "Cs"} for c in value):
        raise InvalidFolderError("folder names cannot contain separators or control characters")
    clean = unicodedata.normalize("NFC", value.strip())
    if not 1 <= len(clean) <= 80:
        raise InvalidFolderError("folder names must contain 1 to 80 characters")
    return clean


def _valid_id(value: Any) -> bool:
    return isinstance(value, str) and FOLDER_ID_RE.fullmatch(value) is not None


def _require_folder(data: dict, folder_id: Any) -> None:
    if not _valid_id(folder_id):
        raise InvalidFolderError("invalid folder id")
    if folder_id not in data["folders"]:
        raise FolderNotFoundError("folder not found")


def _unique(data: dict, name: str, exclude: str | None = None) -> None:
    if any(fid != exclude and name.casefold() == existing.casefold() for fid, existing in data["folders"].items()):
        raise DuplicateFolderError("folder name already exists")


def _object(pairs: list[tuple[str, Any]]) -> dict:
    data: dict = {}
    for key, value in pairs:
        if key in data:
            raise ValueError("duplicate key in folder index")
        data[key] = value
    return data


def _read(sessions: Path) -> dict:
    path = sessions / STATE_NAME
    if path.is_symlink():
        raise FolderStorageError("refusing symlinked folder index")
    try:
        data = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_object)
    except FileNotFoundError:
        # Only an absent index means the user has not created any folders yet.
        return {"version": 1, "folders": {}, "assignments": {}}
    except (OSError, ValueError) as exc:
        raise FolderStorageError("folder index is unreadable") from exc
    if not isinstance(data, dict) or set(data) != {"version", "folders", "assignments"}:
        raise FolderStorageError("invalid folder index")
    if type(data["version"]) is not int or data["version"] != 1:
        raise FolderStorageError("unsupported folder index version")
    if not isinstance(data["folders"], dict) or not isinstance(data["assignments"], dict):
        raise FolderStorageError("invalid folder index mappings")
    names: set[str] = set()
    for fid, name in data["folders"].items():
        try:
            clean = _name(name)
        except InvalidFolderError as exc:
            raise FolderStorageError("invalid stored folder name") from exc
        if not _valid_id(fid) or name != clean or clean.casefold() in names:
            raise FolderStorageError("invalid or duplicate stored folder")
        names.add(clean.casefold())
    for sid, fid in data["assignments"].items():
        if not lib.SESSION_ID_RE.fullmatch(sid) or not _valid_id(fid) or fid not in data["folders"]:
            raise FolderStorageError("invalid stored folder assignment")
    return data


def _write(sessions: Path, data: dict) -> None:
    sessions.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=sessions, prefix=f"{STATE_NAME}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, sessions / STATE_NAME)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


@contextmanager
def _edit(sessions: Path):
    with _lock:
        data = _read(sessions)
        yield data
        _write(sessions, data)


def _rows(sessions: Path, data: dict) -> list[dict[str, Any]]:
    counts = dict.fromkeys(data["folders"], 0)
    reports = lib.reports_index(sessions)
    for sid, fid in data["assignments"].items():
        entry = lib.resolve_session_dir(sid, sessions)
        if entry is not None and lib.session_status(entry, lib.report_for(sid, reports)) is not None:
            counts[fid] += 1
    return [
        {"id": fid, "name": name, "session_count": counts[fid]}
        for fid, name in sorted(data["folders"].items(), key=lambda item: item[1].casefold())
    ]


def list_folders(sessions: Path) -> list[dict[str, Any]]:
    """Folders sorted by name, counting only visible sessions (excluding trash)."""
    with _lock:
        return _rows(sessions, _read(sessions))


def create_folder(sessions: Path, name: Any) -> dict[str, Any]:
    """Create an opaque id; reject invalid or duplicate names before writing."""
    clean = _name(name)
    with _edit(sessions) as data:
        _unique(data, clean)
        fid = uuid.uuid4().hex
        data["folders"][fid] = clean
    return {"id": fid, "name": clean, "session_count": 0}


def rename_folder(sessions: Path, folder_id: str, name: Any) -> dict[str, Any]:
    """Rename an existing folder without changing its id or assignments."""
    clean = _name(name)
    with _edit(sessions) as data:
        _require_folder(data, folder_id)
        _unique(data, clean, exclude=folder_id)
        data["folders"][folder_id] = clean
        return next(row for row in _rows(sessions, data) if row["id"] == folder_id)


def delete_folder(sessions: Path, folder_id: str) -> None:
    """Unfile every assigned session, including trash; never touch recording files."""
    with _edit(sessions) as data:
        _require_folder(data, folder_id)
        del data["folders"][folder_id]
        data["assignments"] = {sid: fid for sid, fid in data["assignments"].items() if fid != folder_id}


def assign_session(sessions: Path, session_id: str, folder_id: str | None) -> None:
    """Assign a visible session to an existing folder, or unassign with None.

    Invalid recording ids raise InvalidRecordingIdError; unknown, symlinked or
    empty sessions raise RecordingNotFoundError. Invalid/unknown folders have
    their own errors. Storage failures always propagate to the caller.
    """
    if not isinstance(session_id, str) or not lib.SESSION_ID_RE.fullmatch(session_id):
        raise lib.InvalidRecordingIdError("invalid recording id")
    with _edit(sessions) as data:
        if folder_id is not None:
            _require_folder(data, folder_id)
        entry = lib.resolve_session_dir(session_id, sessions)
        if entry is None or lib.session_status(entry, lib.report_for(session_id, lib.reports_index(sessions))) is None:
            raise lib.RecordingNotFoundError("recording not found")
        if folder_id is None:
            data["assignments"].pop(session_id, None)
        else:
            data["assignments"][session_id] = folder_id


def folder_assignments(sessions: Path, folder_id: str | None = None) -> dict[str, str]:
    """Read a snapshot, validating an optional filter (None: all, 'none': unfiled).

    Missing state is an empty library. Invalid filters, unknown folders and
    corrupt/unreadable state raise; callers must never replace them with {}.
    """
    with _lock:
        data = _read(sessions)
        if folder_id is not None and folder_id != "none":
            _require_folder(data, folder_id)
        return data["assignments"]


def display_assignments(sessions: Path, folder_id: str | None = None) -> tuple[dict[str, str], bool]:
    """Assignments for display: ``(assignments, available)``.

    A folder index that cannot be read (corrupt, symlinked, unknown version,
    unreadable) yields ``({}, False)`` instead of raising, and the error is
    logged once per distinct error. Only reads degrade: every write still goes
    through ``_edit`` and refuses. A malformed or unknown filter on a readable
    index still raises, as in ``folder_assignments``.
    """
    try:
        return folder_assignments(sessions, folder_id), True
    except FolderStorageError as exc:
        key = f"{sessions}|{exc}|{exc.__cause__!r}"
        with _lock:
            first = key not in _logged_errors
            _logged_errors.add(key)
        if first:
            logger.error("Folder index unavailable, listing without folders: %s (%r)", exc, exc.__cause__)
        return {}, False
