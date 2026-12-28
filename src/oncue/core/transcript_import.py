"""Import a Fireflies transcript (JSON or Markdown download) as a transcript-only library session.

The format is judged by content, never by file name. Anything that is not exactly one of the two
formats is refused with a stable reason code; a partial transcript is never returned.
"""

from __future__ import annotations

import datetime as _dt
import json
import os
import re
import shutil
from dataclasses import dataclass
from pathlib import Path

from oncue.core.recording_import import title_from_name
from oncue.core.recording_library import (
    METADATA_NAME,
    RENAME_TITLE_MAX_CHARS,
    TRANSCRIPT_NAME,
    RecordingLibraryError,
    new_session_id,
)

TRANSCRIPT_IMPORT_SOURCE = "transcript_import"
PLACEHOLDER_TITLE = "meeting intelligence"
_SESSION_ID_ATTEMPTS = 5

INVALID_ENCODING = "invalid_encoding"
UNKNOWN_FORMAT = "unknown_format"
INVALID_JSON = "invalid_json"
INVALID_ELEMENT = "invalid_element"
INVALID_TIME = "invalid_time"
TIMES_BACKWARDS = "times_backwards"
UNEXPECTED_LINE = "unexpected_line"
INVALID_DATE = "invalid_date"
NO_SEGMENTS = "no_segments"

_TIME_RE = re.compile(r"(?:(\d{1,2}):)?([0-5]\d):([0-5]\d)")
_SEGMENT_RE = re.compile(r"\*\*(.+?)\*\* \*\[([0-9:]+)\]\*:(?: (.*))?")
_DATE_PREFIX = "**Meeting Date:**"
_DATE_RE = re.compile(
    r"\*\*Meeting Date:\*\* (\d{1,2})(st|nd|rd|th) ([A-Z][a-z]{2}), (\d{4}) - (\d{1,2}):([0-5]\d) (AM|PM)")
_MONTHS = {m: i for i, m in enumerate(
    ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"), start=1)}
_JSON_FIELDS = (("sentence", str), ("startTime", str), ("endTime", str), ("speaker_name", str), ("speaker_id", int))


class TranscriptImportError(RecordingLibraryError):
    """The file is not exactly a Fireflies JSON or Markdown transcript; ``reason`` is a stable code."""

    def __init__(self, reason: str, detail: str = "") -> None:
        super().__init__(f"{reason}: {detail}" if detail else reason)
        self.reason = reason


@dataclass(frozen=True)
class ParsedTranscript:
    segments: list[dict]  # {"start": seconds, "label": speaker, "text": sentence}
    title: str | None
    started: _dt.datetime | None  # naive local time
    duration_ms: int


def _seconds(value: str) -> int:
    match = _TIME_RE.fullmatch(value)
    if match is None:
        raise TranscriptImportError(INVALID_TIME, f"cannot read time {value[:20]!r}")
    hours, minutes, secs = match.groups()
    return int(hours or 0) * 3600 + int(minutes) * 60 + int(secs)


def _clean_speaker(value: str) -> str:
    name = value.strip()
    if not name or any(ord(c) < 32 or ord(c) == 127 for c in name):
        raise TranscriptImportError(INVALID_ELEMENT, "empty or unsafe speaker name")
    return name


def _add_segment(segments: list[dict], start: int, speaker: str, sentence: str) -> None:
    if segments and start < segments[-1]["start"]:
        raise TranscriptImportError(TIMES_BACKWARDS, f"segment at {start}s starts before the previous one")
    text = " ".join(sentence.split())
    if text:  # an empty sentence carries no words and no line; its time was still checked above
        segments.append({"start": start, "label": speaker, "text": text})


def _parse_json(text: str) -> ParsedTranscript:
    def refuse_constant(name: str) -> None:
        raise TranscriptImportError(INVALID_JSON, f"{name} is not JSON")

    try:
        data = json.loads(text, parse_constant=refuse_constant)
    except ValueError as exc:
        if isinstance(exc, TranscriptImportError):
            raise
        raise TranscriptImportError(INVALID_JSON, "not valid JSON") from exc
    if not isinstance(data, list):
        raise TranscriptImportError(UNKNOWN_FORMAT, "JSON must be a top-level array")
    segments: list[dict] = []
    last_end = 0
    for index, element in enumerate(data):
        if not isinstance(element, dict):
            raise TranscriptImportError(INVALID_ELEMENT, f"element {index} is not an object")
        for field, kind in _JSON_FIELDS:
            value = element.get(field)
            if not isinstance(value, kind) or isinstance(value, bool):
                raise TranscriptImportError(INVALID_ELEMENT, f"element {index} field {field} is missing or wrong")
        start, end = _seconds(element["startTime"]), _seconds(element["endTime"])
        if end < start:
            raise TranscriptImportError(TIMES_BACKWARDS, f"element {index} ends before it starts")
        _add_segment(segments, start, _clean_speaker(element["speaker_name"]), element["sentence"])
        last_end = end
    if not segments:
        raise TranscriptImportError(NO_SEGMENTS, "the transcript holds no sentences")
    return ParsedTranscript(segments, None, None, last_end * 1000)


def _ordinal_ok(day: int, suffix: str) -> bool:
    expected = "th" if 10 <= day % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(day % 10, "th")
    return suffix == expected


def _parse_date(line: str) -> _dt.datetime:
    match = _DATE_RE.fullmatch(line)
    if match is None:
        raise TranscriptImportError(INVALID_DATE, "cannot read the meeting date")
    day, suffix, month, year, hour, minute, meridiem = match.groups()
    if month not in _MONTHS or not _ordinal_ok(int(day), suffix) or not 1 <= int(hour) <= 12:
        raise TranscriptImportError(INVALID_DATE, "cannot read the meeting date")
    hour24 = int(hour) % 12 + (12 if meridiem == "PM" else 0)
    try:
        return _dt.datetime(int(year), _MONTHS[month], int(day), hour24, int(minute))
    except ValueError as exc:
        raise TranscriptImportError(INVALID_DATE, "the meeting date does not exist") from exc


def _parse_markdown(text: str) -> ParsedTranscript:
    lines = text.splitlines()
    title = lines[0][2:].strip()
    started: _dt.datetime | None = None
    body_at: int | None = None
    for index, line in enumerate(lines[1:], start=1):
        if line.strip() == "---":
            body_at = index + 1
            break
        if line.startswith(_DATE_PREFIX) and started is None:
            started = _parse_date(line.rstrip())
        elif line.strip():
            raise TranscriptImportError(UNEXPECTED_LINE, f"line {index + 1} is not part of the header")
    if body_at is None:
        raise TranscriptImportError(UNKNOWN_FORMAT, "no --- line after the header")
    segments: list[dict] = []
    last_start = 0
    for number, line in enumerate(lines[body_at:], start=body_at + 1):
        if not line.strip():
            continue
        match = _SEGMENT_RE.fullmatch(line)
        if match is None:
            raise TranscriptImportError(UNEXPECTED_LINE, f"line {number} is not a segment")
        speaker, stamp, sentence = match.groups()
        last_start = _seconds(stamp)
        _add_segment(segments, last_start, _clean_speaker(speaker), sentence or "")
    if not segments:
        raise TranscriptImportError(NO_SEGMENTS, "the transcript holds no sentences")
    return ParsedTranscript(segments, title or None, started, last_start * 1000)


def parse_transcript(content: bytes) -> ParsedTranscript:
    """Parse a Fireflies JSON or Markdown download; raises ``TranscriptImportError``."""
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise TranscriptImportError(INVALID_ENCODING, "not valid UTF-8") from exc
    head = text.lstrip()
    if head.startswith("["):
        return _parse_json(text)
    if text.startswith("# "):
        return _parse_markdown(text)
    raise TranscriptImportError(UNKNOWN_FORMAT, "neither a JSON array nor a Markdown transcript")


def _write_private(target: Path, text: str) -> None:
    tmp = target.with_name(target.name + ".tmp")
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as out:
        out.write(text)
    os.replace(tmp, target)


def create_transcript_session(
    content: bytes, sessions: Path, original_name: str, now: _dt.datetime | None = None
) -> Path:
    """Parse ``content`` and write it as a new transcript-only session; returns the folder.

    A refused file leaves no folder; any later failure removes only the folder created here.
    """
    from oncue.modules.transcriber.postcall import format_transcript
    from oncue.notetaker import i18n as nt_i18n
    from oncue.notetaker.sessions import render_transcript_md

    fallback_title = title_from_name(original_name)
    parsed = parse_transcript(content)
    heading = (parsed.title or "").strip()
    placeholder = not heading or heading.casefold() == PLACEHOLDER_TITLE
    title = fallback_title if placeholder else heading[:RENAME_TITLE_MAX_CHARS]
    started = parsed.started or now or _dt.datetime.now()
    sessions.mkdir(parents=True, exist_ok=True)
    session: Path | None = None
    for _ in range(_SESSION_ID_ATTEMPTS):
        candidate = sessions / new_session_id(started)
        try:
            candidate.mkdir(mode=0o700)
        except FileExistsError:
            continue
        session = candidate
        break
    if session is None:
        raise RecordingLibraryError("could not allocate a session id")
    try:
        metadata = {
            "session_id": session.name,
            "title": title,
            "started_at": started.astimezone().isoformat(timespec="seconds"),
            "duration_ms": parsed.duration_ms,
            "stream_labels": [],
            "source": TRANSCRIPT_IMPORT_SOURCE,
        }
        _write_private(session / METADATA_NAME, json.dumps(metadata, indent=2))
        body = format_transcript(parsed.segments)
        _write_private(session / TRANSCRIPT_NAME, render_transcript_md(session, body, nt_i18n.language()))
    except BaseException:
        shutil.rmtree(session)
        raise
    return session
