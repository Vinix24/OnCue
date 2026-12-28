"""Import a WAV recorded elsewhere as a new library session.

Accepts what the recorder writes (16 kHz, 16-bit, mono PCM), judged by header, never by name.
"""

from __future__ import annotations

import datetime as _dt
import json
import os
import shutil
import wave
from pathlib import Path

from oncue.core.recording_library import (
    METADATA_NAME,
    RENAME_TITLE_MAX_CHARS,
    RecordingLibraryError,
    new_session_id,
)

IMPORT_TRACK_LABEL = "self"
IMPORT_SOURCE = "import"
ACCEPTED_FORMAT = (16000, 2, 1)  # sample rate, bytes per sample, channels
FILE_NAME_MAX_CHARS = 255
_SESSION_ID_ATTEMPTS = 5


class InvalidImportNameError(RecordingLibraryError):
    """The original file name is empty, too long, path-like or holds control characters."""


class InvalidWavError(RecordingLibraryError):
    """The file is not a PCM WAV in the format the transcriber reads, or holds no audio."""


def title_from_name(original_name: str) -> str:
    """The library title: the file name without its extension. Path-like or control-character names are refused."""
    name = (original_name or "").strip()
    unsafe = any(c in name for c in "/\\") or any(ord(c) < 32 or ord(c) == 127 for c in name)
    if not name or len(name) > FILE_NAME_MAX_CHARS or unsafe or name in (".", ".."):
        raise InvalidImportNameError("unsafe file name")
    title = Path(name).stem.strip() or name
    return title[:RENAME_TITLE_MAX_CHARS]


def _data_payload_bytes(path: Path, size: int) -> int | None:
    """Bytes actually present after the ``data`` chunk header, or None when no data chunk is found."""
    with path.open("rb") as handle:
        if handle.read(12)[8:12] != b"WAVE":
            return None
        while True:
            header = handle.read(8)
            if len(header) < 8:
                return None
            chunk_size = int.from_bytes(header[4:8], "little")
            if header[:4] == b"data":
                return max(0, min(chunk_size, size - handle.tell()))
            handle.seek(chunk_size + (chunk_size & 1), os.SEEK_CUR)


def validate_wav(path: Path) -> float:
    """Duration in ms of a valid import; raises ``InvalidWavError``. The size cap applies while streaming."""
    size = path.stat().st_size
    try:
        with wave.open(str(path), "rb") as wav:
            rate, width, channels, frames = (
                wav.getframerate(), wav.getsampwidth(), wav.getnchannels(), wav.getnframes())
    except (wave.Error, EOFError) as exc:
        raise InvalidWavError("not a PCM WAV file") from exc
    if (rate, width, channels) != ACCEPTED_FORMAT:
        raise InvalidWavError("WAV must be 16 kHz, 16-bit, mono")
    if frames <= 0:
        raise InvalidWavError("WAV holds no audio")
    declared = frames * width * channels
    present = _data_payload_bytes(path, size)
    if present is None:
        raise InvalidWavError("WAV has no data chunk")
    if present == 0:
        raise InvalidWavError("WAV holds no audio (empty)")
    if present < declared:
        raise InvalidWavError("WAV is truncated: shorter than its header says")
    return frames * 1000 / rate


def create_import_session(
    audio: Path, sessions: Path, original_name: str, now: _dt.datetime | None = None
) -> Path:
    """Validate ``audio`` and move it into a new session folder; returns the folder.

    ``audio`` must be on the same filesystem as ``sessions``. A failure removes only the folder created here.
    """
    title = title_from_name(original_name)
    duration_ms = validate_wav(audio)
    sessions.mkdir(parents=True, exist_ok=True)
    started = now or _dt.datetime.now()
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
            "duration_ms": int(round(duration_ms)),
            "stream_labels": [IMPORT_TRACK_LABEL],
            "source": IMPORT_SOURCE,
        }
        target = session / METADATA_NAME
        tmp = target.with_name(target.name + ".tmp")
        with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as out:
            out.write(json.dumps(metadata, indent=2))
        os.replace(tmp, target)
        os.replace(audio, session / f"{IMPORT_TRACK_LABEL}.wav")
    except BaseException:
        shutil.rmtree(session)
        raise
    return session
