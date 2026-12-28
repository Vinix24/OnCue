"""Read-only view of the notetaker recordings under ``data/sessions/``.

Shared by the one server (library pages and ``/api/sessions``)
and the MCP bridge (``list_recordings`` / ``get_recording``), so both readers
use one definition of the session id, the report link, the status and the
summary shape. Every path is validated here: a session id is a direct child of
the sessions dir, symlinks are refused, and nothing is read outside the tree.
"""

from __future__ import annotations

import datetime as _dt
import json
import logging
import os
import re
import secrets
import sys
import tempfile
import threading
from pathlib import Path
from typing import Any

from oncue.core import i18n
from oncue.core.paths import resolve_app_path

logger = logging.getLogger(__name__)

SESSION_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
SESSION_DIR_FORMAT = "%Y%m%d-%H%M%S"
# A recording id: the start time plus, since the one server, ``-`` and 6 lowercase base32
# characters, so two starts in one second never share a folder. Old ids have no suffix.
SESSION_ID_SUFFIX_ALPHABET = "abcdefghijklmnopqrstuvwxyz234567"
NOTETAKER_ID_RE = re.compile(r"^\d{8}-\d{6}(-[a-z2-7]{6})?$")
TRANSCRIPT_NAME = "transcript.md"
METADATA_NAME = "metadata.json"
REPORTS_DIR_NAME = "reports"
PENDING_MARKER = ".transcribe-pending"
RECORDING_MARKER = ".recording"
# Set while the Live coach report may still read the audio; the last of report and transcription removes it.
REPORT_PENDING_MARKER = ".report-pending"
TRANSCRIPTION_FAILED_NAME = "transcription-failed.txt"
RECOVERY_FAILED_NAME = "recovery-failed.txt"
# The two tracks the notetaker writes; the only files a keep-audio=false run may delete.
NOTETAKER_AUDIO_LABELS = ("prospect", "self")
AUDIO_GLOB = "*.wav"
REPORT_NAME_RE = re.compile(r"^\d{4}-\d\d-\d\dT\d\d-\d\d-\d\d_(?P<id>.+)_report\.json$")

# A full one-hour call is roughly 60k characters of transcript. The cap keeps a
# pathological file from being pasted into an MCP host in one tool result; when
# it bites, the output says so explicitly.
TRANSCRIPT_MAX_CHARS = 100_000
# The shared summary keys the library and the MCP tools return.
SUMMARY_TEXT_KEYS = ("short_summary", "overview")
SUMMARY_LIST_KEYS = ("keywords", "action_items", "open_questions")

# Upper bound for list_recordings, independent of what a host asks for.
LIST_RECORDINGS_MAX_LIMIT = 200

# What a recording is, as the library table shows it.
TYPE_CALL = "call"
TYPE_MEETING = "meeting"
TYPE_SELF = "self"
# The tap label the recorder writes for the other side of the conversation.
OTHER_SIDE_LABEL = "prospect"
CALL_SOURCE = "audiotee_call"
RENAME_TITLE_MAX_CHARS = 120
SEARCH_QUERY_MAX_CHARS = 200
SEARCH_LINE_MAX_CHARS = 300
_rename_lock = threading.Lock()


class RecordingLibraryError(Exception):
    """A recording could not be read; the message is safe to show to a user."""


class InvalidRecordingIdError(RecordingLibraryError):
    """The id does not match the session-id pattern."""


class RecordingNotFoundError(RecordingLibraryError):
    """The id is valid but no readable session with that id exists."""


class InvalidTitleError(RecordingLibraryError):
    """The new title is empty, too long or contains control characters."""


class RecordingBusyError(RecordingLibraryError):
    """The recording is still running; its metadata is not final yet."""


def default_sessions_dir() -> Path:
    """The notetaker sessions dir in this install (repo checkout, pip install or .app)."""
    return resolve_app_path("data/sessions").resolve()


def read_json(path: Path) -> dict | None:
    """A JSON object from ``path``.

    A missing file is ``None`` quietly; a corrupt or unreadable one is ``None``
    with a warning. Callers that need the failure to surface must not use this
    for evidence -- it is for the optional metadata/report files next to a
    recording, where "absent" and "corrupt" both mean "no summary".
    """
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        logger.warning("Unreadable %s: %s", path, exc)
        return None
    return data if isinstance(data, dict) else None


def reports_index(sessions: Path, *, strict: bool = False) -> dict[str, Path]:
    """Session id -> newest report file.

    ``write_report`` names a report ``<timestamp>_<session_id>_report.json`` in
    ``data/reports/`` (next to the sessions dir) and the report carries the same
    ``session_id``. Both must agree with the directory name, exactly; no
    substring or prefix match.

    The reports directory and every report file must be real entries inside the
    resolved data dir (the sessions dir's parent). A symlinked reports dir, a
    symlinked report, or a path that resolves outside the data dir is refused:
    it is skipped, never read, and the session behaves as if it had no report.
    With strict=True, unsafe entries and read failures raise OSError for erasure callers.
    """
    index: dict[str, Path] = {}
    data_dir = Path(sessions).resolve().parent
    reports_dir = data_dir / REPORTS_DIR_NAME
    if reports_dir.is_symlink():
        if strict:
            raise OSError("refusing symlinked reports directory")
        logger.warning("Refusing symlinked reports dir: %s", reports_dir)
        return index
    try:
        if not reports_dir.is_dir():
            if strict and reports_dir.exists():
                raise OSError("reports directory is not a directory")
            return index
        resolved_dir = reports_dir.resolve(strict=True)
        names = sorted(resolved_dir.iterdir())
    except FileNotFoundError:
        return index
    except OSError as exc:
        if strict:
            raise
        logger.warning("Cannot read the reports dir: %s", exc)
        return index
    if resolved_dir != reports_dir:
        logger.warning("Reports dir resolves outside the data directory: %s", reports_dir)
        return index
    for path in names:  # sorted by timestamp prefix, so a later report replaces an earlier one
        match = REPORT_NAME_RE.match(path.name)
        if not match:
            continue
        resolved = _resolved_file(resolved_dir, path)
        if resolved is None:
            if strict:
                raise OSError("refusing unsafe report file")
            logger.warning("Refusing report outside the reports dir: %s", path)
            continue
        index[match.group("id")] = resolved
    return index


def report_for(session_id: str, index: dict[str, Path]) -> dict | None:
    path = index.get(session_id)
    if path is None:
        return None
    if path.is_symlink():
        logger.warning("Refusing symlinked report: %s", path)
        return None
    report = read_json(path)
    if report is not None and report.get("session_id") != session_id:
        logger.warning("Report %s names another session; not linked", path)
        return None
    return report


def _resolved_file(base: Path, path: Path) -> Path | None:
    """``path`` resolved only when it is a real file directly under ``base``.

    None when it is a symlink, missing, not a file or outside ``base``.
    """
    try:
        if path.is_symlink():
            return None
        resolved = path.resolve(strict=True)
    except OSError:
        return None
    if resolved.parent != base or not resolved.is_file():
        return None
    return resolved


def read_metadata(session_dir: Path) -> dict | None:
    """A session's ``metadata.json``, or None when absent, symlinked or outside.

    A symlinked or escaping metadata is refused and never read.
    """
    path = session_dir / METADATA_NAME
    if path.is_symlink():
        logger.warning("Refusing symlinked metadata in %s", session_dir.name)
        return None
    resolved = _resolved_file(session_dir, path)
    return read_json(resolved) if resolved is not None else None


def has_summary(report: dict | None) -> bool:
    return bool(report) and any(str(report.get(key) or "").strip() for key in SUMMARY_TEXT_KEYS)


def summary_fields(report: dict | None) -> dict[str, Any] | None:
    """The summary block for a linked report, or None when it carries no summary."""
    if not has_summary(report):
        return None
    assert report is not None  # has_summary() guarantees it
    return {
        key: report.get(key) or ([] if key in SUMMARY_LIST_KEYS else "")
        for key in SUMMARY_TEXT_KEYS + SUMMARY_LIST_KEYS
    }


# Every valid library session id can go to the trash, including legacy UUIDs.
TRASHABLE_ID_RE = SESSION_ID_RE


def new_session_id(now: _dt.datetime | None = None) -> str:
    """``<YYYYmmdd-HHMMSS>-<6 chars a-z2-7>`` for a recording starting ``now`` (local time)."""
    suffix = "".join(secrets.choice(SESSION_ID_SUFFIX_ALPHABET) for _ in range(6))
    return f"{(now or _dt.datetime.now()):{SESSION_DIR_FORMAT}}-{suffix}"


def parse_session_name(name: str) -> _dt.datetime | None:
    """The local start time in a recording id (its first 15 characters), or None for another name."""
    if not NOTETAKER_ID_RE.fullmatch(name):
        return None
    try:
        return _dt.datetime.strptime(name[:15], SESSION_DIR_FORMAT)
    except ValueError:
        return None


def session_started_at(session_dir: Path, *, allow_mtime: bool = True) -> _dt.datetime:
    """Start (naive local): name, metadata, then mtime. Without ``allow_mtime``, unreadable starts raise ValueError."""
    parsed = parse_session_name(session_dir.name)
    if parsed is not None:
        return parsed
    try:
        stamp = str((read_metadata(session_dir) or {})["started_at"])
        return _dt.datetime.fromisoformat(stamp).astimezone().replace(tzinfo=None)
    except (KeyError, ValueError) as exc:
        if not allow_mtime:
            raise ValueError("Recording start time is unreadable") from exc
        return _dt.datetime.fromtimestamp(session_dir.stat().st_mtime)


def _pid_alive(pid: int) -> bool:
    """Whether ``pid`` may still be running; anything we cannot tell stays alive (busy)."""
    if sys.platform == "win32":
        # os.kill(pid, 0) is CTRL_C_EVENT there, not a probe: a foreign pid stays busy.
        return True
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except (PermissionError, OSError, OverflowError):
        return True
    return True


def is_busy(session_dir: Path) -> bool:
    """True while the recording is being made or waits for transcription.

    A ``.recording`` marker counts only while its owner (pid in the owner file) is
    this process or still alive; a marker whose owner is gone is a crash leftover.
    An unreadable owner file stays busy.
    """
    if (session_dir / PENDING_MARKER).exists():
        return True
    marker = session_dir / RECORDING_MARKER
    if not marker.exists():
        return False
    try:
        pid = json.loads(marker.read_text(encoding="utf-8")).get("pid")
    except (OSError, ValueError, AttributeError):
        return True
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return True
    return pid == os.getpid() or _pid_alive(pid)


def session_status(session_dir: Path, report: dict | None) -> str | None:
    """The state of a session, derived from its markers and files (never assumed).

    In order: ``recording`` (.recording), ``transcribing`` (.transcribe-pending),
    ``failed`` (transcription-failed.txt or recovery-failed.txt), ``ready``
    (transcript.md, or a linked report), ``incomplete`` (audio but nothing
    else). None: no transcript, no report and no audio, so there is nothing to
    show and the directory is skipped.
    """
    if (session_dir / RECORDING_MARKER).exists():
        return "recording"
    if (session_dir / PENDING_MARKER).exists():
        return "transcribing"
    if (session_dir / TRANSCRIPTION_FAILED_NAME).exists() or (session_dir / RECOVERY_FAILED_NAME).exists():
        return "failed"
    if (session_dir / TRANSCRIPT_NAME).is_file() or report is not None:
        return "ready"
    if next(session_dir.glob(AUDIO_GLOB), None) is not None:
        return "incomplete"
    return None


def started_at(session_dir: Path, report: dict | None, *, allow_mtime: bool = True) -> _dt.datetime:
    """Library start time; ``allow_mtime=False`` requires a readable start, raising ValueError otherwise."""
    parsed = parse_session_name(session_dir.name)
    if parsed is not None:
        return parsed
    try:
        return _dt.datetime.fromisoformat(str((report or {})["call_started_at"])).astimezone().replace(tzinfo=None)
    except (KeyError, ValueError):
        return session_started_at(session_dir, allow_mtime=allow_mtime)


def duration_s(session_dir: Path, report: dict | None) -> int | None:
    for data, key in ((read_metadata(session_dir), "duration_ms"), (report, "call_duration_ms")):
        try:
            return int(round(float((data or {})[key]) / 1000))
        except (KeyError, TypeError, ValueError):
            continue
    return None


def audio_removed(session_dir: Path, metadata: dict | None) -> bool:
    """True only when metadata says the audio was removed *and* no WAV is left."""
    if not metadata or metadata.get("audio_removed") is not True:
        return False
    return not any((session_dir / f"{label}.wav").exists() for label in NOTETAKER_AUDIO_LABELS)


def recording_type(metadata: dict | None) -> str:
    """``call``, ``meeting`` or ``self`` (recorded by me), from the session metadata.

    ``prospect_source == "audiotee_call"`` is the phone-call tap. A recording whose
    other-side track is absent (``stream_labels``) or failed (``failed_streams``)
    holds only the microphone. Everything else was a tapped meeting; metadata
    that says nothing (older or recovered sessions) is also read as a meeting.
    """
    data = metadata or {}
    if data.get("prospect_source") == CALL_SOURCE:
        return TYPE_CALL
    labels = data.get("stream_labels")
    failed = data.get("failed_streams")
    if isinstance(labels, list) and OTHER_SIDE_LABEL not in labels:
        return TYPE_SELF
    if isinstance(failed, dict) and OTHER_SIDE_LABEL in failed:
        return TYPE_SELF
    return TYPE_MEETING


_AUTO_TITLE_KEYS = {TYPE_CALL: "auto_title_call", TYPE_MEETING: "auto_title_meeting", TYPE_SELF: "auto_title_recording"}


def auto_title(rec_type: str, started: _dt.datetime, lang: str) -> str:
    """ "Call 20 Nov, 19:11": type and moment only, never a number or a name."""
    months = str(i18n.t("library.months_short", lang=lang)).split()
    when = f"{started.day} {months[started.month - 1]}, {started:%H:%M}"
    return str(i18n.t(f"library.{_AUTO_TITLE_KEYS[rec_type]}", lang=lang, date=when))


def session_summary(session_dir: Path, report: dict | None, lang: str | None = None) -> dict[str, Any] | None:
    """The library row of one session, or None when the directory has nothing to show.

    With ``lang`` a recording without its own title gets the automatic title in
    that language; without it the title falls back to the plain timestamp (the
    MCP tools' shape).
    """
    status = session_status(session_dir, report)
    if status is None:
        return None
    started = started_at(session_dir, report)
    metadata = read_metadata(session_dir) or {}
    title = str(metadata.get("title") or "").strip()
    rec_type = recording_type(metadata)
    fallback = auto_title(rec_type, started, lang) if lang else started.strftime("%Y-%m-%d %H:%M")
    return {
        "id": session_dir.name,
        "title": title or fallback,
        "type": rec_type,
        "date": started.strftime("%Y-%m-%d"),
        "started": started.isoformat(timespec="seconds"),
        "duration_s": duration_s(session_dir, report),
        "status": status,
        "deletable": bool(TRASHABLE_ID_RE.fullmatch(session_dir.name)) and not is_busy(session_dir),
        "has_summary": has_summary(report),
        "audio_removed": audio_removed(session_dir, metadata),
    }


def resolve_session_dir(session_id: str | None, sessions: Path) -> Path | None:
    """Resolve a session id to a direct child of ``sessions``, or None.

    Refuses anything that is not a plain id (no ``..``, no separators), a
    symlinked session directory, and any resolve that leaves the sessions dir.
    """
    if not session_id or not SESSION_ID_RE.fullmatch(session_id):
        return None
    base = Path(sessions).resolve()
    candidate = base / session_id
    if candidate.is_symlink():
        return None
    try:
        resolved = candidate.resolve(strict=True)
    except OSError:
        return None
    if resolved.parent != base or not resolved.is_dir():
        return None
    return resolved


def read_transcript(session_dir: Path, *, truncate: bool = True) -> tuple[str | None, bool]:
    """``(text, truncated)`` for a session's transcript.

    ``truncate=False`` reads the complete transcript for a download; MCP callers
    retain the default character limit.
    ``None`` means the session has no transcript (e.g. a copilot session whose
    only record is the report). A read that fails raises ``OSError``; a
    symlinked transcript or a resolve that leaves the session raises
    ``RecordingLibraryError`` -- never a silent empty transcript.
    """
    path = session_dir / TRANSCRIPT_NAME
    if path.is_symlink():
        raise RecordingLibraryError(f"refusing symlinked transcript in {session_dir.name}")
    if not path.is_file():
        return None, False
    resolved = path.resolve()
    if resolved.parent != session_dir:
        raise RecordingLibraryError(f"refusing transcript outside {session_dir.name}")
    text = resolved.read_text(encoding="utf-8")
    if truncate and len(text) > TRANSCRIPT_MAX_CHARS:
        return text[:TRANSCRIPT_MAX_CHARS], True
    return text, False


def _duration_minutes(seconds: int | None) -> float | None:
    return round(seconds / 60, 1) if seconds is not None else None


def list_recording_rows(sessions: Path, limit: int = 20, query: str | None = None) -> list[dict[str, Any]]:
    """Newest-first recording rows, optionally filtered on title or date."""
    base = Path(sessions)
    index = reports_index(base)
    needle = query.strip().casefold() if isinstance(query, str) and query.strip() else None
    rows: list[dict[str, Any]] = []
    for entry in base.iterdir() if base.is_dir() else []:
        if not entry.is_dir() or entry.is_symlink() or not SESSION_ID_RE.fullmatch(entry.name):
            continue
        row = session_summary(entry, report_for(entry.name, index))
        if row is None:
            continue
        if needle and needle not in f"{row['title']} {row['date']}".casefold():
            continue
        rows.append(row)
    rows.sort(key=lambda row: (row["started"], row["id"]), reverse=True)
    return [
        {
            "id": row["id"],
            "title": row["title"],
            "date": row["date"],
            "duration_minutes": _duration_minutes(row["duration_s"]),
            "has_summary": row["has_summary"],
        }
        for row in rows[: max(1, min(int(limit), LIST_RECORDINGS_MAX_LIMIT))]
    ]


def recording_detail(sessions: Path, session_id: str | None) -> dict[str, Any]:
    """One recording: id, title, date, duration, transcript and summary.

    Raises ``InvalidRecordingIdError`` for a bad id, ``RecordingNotFoundError`` when no
    readable session matches, and lets ``OSError`` propagate when a file that
    exists cannot be read.
    """
    if not session_id or not SESSION_ID_RE.fullmatch(session_id):
        raise InvalidRecordingIdError("invalid recording id")
    session_dir = resolve_session_dir(session_id, sessions)
    if session_dir is None:
        raise RecordingNotFoundError(f"recording not found: {session_id}")
    report = report_for(session_id, reports_index(Path(sessions)))
    row = session_summary(session_dir, report)
    if row is None:
        raise RecordingNotFoundError(f"recording not found: {session_id}")
    transcript, truncated = read_transcript(session_dir)
    return {
        "id": row["id"],
        "title": row["title"],
        "date": row["date"],
        "duration_minutes": _duration_minutes(row["duration_s"]),
        "transcript": transcript,
        "transcript_truncated": truncated,
        "transcript_note": (f"Transcript truncated at {TRANSCRIPT_MAX_CHARS} characters." if truncated else None),
        "summary": summary_fields(report),
    }


def _matching_line(session_dir: Path, needle: str) -> dict[str, Any] | None:
    """First transcript line containing ``needle``. An unreadable transcript is logged and is no hit
    for this session only."""
    try:
        text, _ = read_transcript(session_dir)
    except (OSError, RecordingLibraryError) as exc:
        logger.warning("Search skipped the transcript of %s: %s", session_dir.name, exc)
        return None
    for number, line in enumerate((text or "").splitlines()):
        if needle in line.casefold():
            return {"line_no": number, "line": line.strip()[:SEARCH_LINE_MAX_CHARS]}
    return None


def library_rows(
    sessions: Path, lang: str, query: str | None = None, *, folder_id: str | None = None,
) -> list[dict[str, Any]]:
    """Newest-first rows. With ``query``: title or transcript hits only, each with ``match``
    (first matching line, None for a title-only hit). ``folder_id='none'`` selects
    unfiled sessions; an omitted filter selects all. Folder errors propagate."""
    from oncue.core.recording_folders import folder_assignments

    base = Path(sessions)
    return _rows_with(base, lang, query, folder_id, folder_assignments(base, folder_id))


def library_listing(
    sessions: Path, lang: str, query: str | None = None, *, folder_id: str | None = None,
) -> tuple[list[dict[str, Any]], bool]:
    """Like ``library_rows`` for display: ``(rows, folders_unavailable)``. An unreadable folder
    index gives rows with ``folder_id`` None (an empty list under a folder filter) and True."""
    from oncue.core.recording_folders import display_assignments

    base = Path(sessions)
    assignments, available = display_assignments(base, folder_id)
    if not available and folder_id is not None:
        return [], True
    return _rows_with(base, lang, query, folder_id, assignments), not available


def _rows_with(
    base: Path, lang: str, query: str | None, folder_id: str | None, assignments: dict[str, str],
) -> list[dict[str, Any]]:
    index = reports_index(base)
    needle = (query or "").strip()[:SEARCH_QUERY_MAX_CHARS].casefold()
    rows: list[dict[str, Any]] = []
    for entry in base.iterdir() if base.is_dir() else []:
        if not entry.is_dir() or entry.is_symlink() or not SESSION_ID_RE.fullmatch(entry.name):
            continue
        row = session_summary(entry, report_for(entry.name, index), lang)
        if row is None:
            continue
        row["folder_id"] = assignments.get(entry.name)
        if folder_id is not None and row["folder_id"] != (None if folder_id == "none" else folder_id):
            continue
        if needle:
            match = _matching_line(entry, needle)
            if match is None and needle not in row["title"].casefold():
                continue
            row["match"] = match
        rows.append(row)
    rows.sort(key=lambda row: (row["started"], row["id"]), reverse=True)
    return rows


def rename_recording(sessions: Path, session_id: str | None, title: Any) -> str:
    """Store ``title`` in the session's ``metadata.json`` and return the stored title.

    Raises ``InvalidRecordingIdError``, ``RecordingNotFoundError``, ``InvalidTitleError``,
    ``RecordingBusyError`` (still recording) or ``RecordingLibraryError`` (metadata
    symlinked, unreadable or not an object: it is never overwritten). The
    read-modify-write runs under one lock and lands through a temp file and
    ``os.replace``.
    """
    if not session_id or not SESSION_ID_RE.fullmatch(session_id):
        raise InvalidRecordingIdError("invalid recording id")
    clean = title.strip() if isinstance(title, str) else ""
    if not clean or len(clean) > RENAME_TITLE_MAX_CHARS or any(ord(ch) < 32 or ord(ch) == 127 for ch in clean):
        raise InvalidTitleError("invalid title")
    session_dir = resolve_session_dir(session_id, sessions)
    if session_dir is None:
        raise RecordingNotFoundError(f"recording not found: {session_id}")
    if (session_dir / RECORDING_MARKER).exists():
        raise RecordingBusyError("recording is still running")
    path = session_dir / METADATA_NAME
    with _rename_lock:
        if path.is_symlink():
            raise RecordingLibraryError(f"refusing symlinked metadata in {session_id}")
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            data = {}
        except (OSError, ValueError) as exc:
            raise RecordingLibraryError(f"metadata of {session_id} is unreadable: {exc}") from exc
        if not isinstance(data, dict):
            raise RecordingLibraryError(f"metadata of {session_id} is not an object")
        data["title"] = clean
        # Exclusive temp file (O_EXCL, 0600): a symlink planted at a fixed temp name is never followed.
        fd, tmp_name = tempfile.mkstemp(dir=session_dir, prefix=f".{METADATA_NAME}.", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(json.dumps(data, indent=2))
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_name, path)
        except BaseException:
            Path(tmp_name).unlink(missing_ok=True)
            raise
    return clean
