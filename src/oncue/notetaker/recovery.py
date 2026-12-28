"""Recovery of sessions a hard stop left half-finished (moved from scripts/record_server.py)."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import struct
import sys
import time
from collections.abc import Callable
from pathlib import Path

from oncue.core.recording_library import (
    PENDING_MARKER,
    RECORDING_MARKER,
    RECOVERY_FAILED_NAME,
    REPORT_PENDING_MARKER,
    TRANSCRIPT_NAME,
    TRANSCRIPTION_FAILED_NAME,
    _pid_alive,
)
from oncue.notetaker.i18n import msg
from oncue.notetaker.sessions import clear_marker, one_line_reason, write_note

logger = logging.getLogger("oncue.record_server")

# A session without metadata.json whose newest WAV is younger than this may be a
# live recording by another process (a second notetaker instance that is still
# recording in the same directory).
RECOVERY_MIN_AGE_S = 60.0

# A finished folder whose owner is alive is skipped only while its metadata.json is younger than this:
# finalize writes the pending marker within milliseconds of it, so an older one is a crash leftover.
FINALISING_GRACE_S = 300.0


def repair_wav(path: Path) -> tuple[int, int, int]:
    """Fix the two header size fields to match the data (never the audio). Returns frames, rate, channels."""
    path.chmod(0o600)  # owner-only, also for a WAV an older version left with default modes
    size = path.stat().st_size
    with path.open("r+b") as f:
        riff = f.read(12)
        if len(riff) < 12 or riff[:4] != b"RIFF" or riff[8:12] != b"WAVE":
            raise ValueError(f"{path.name} is geen WAV-bestand")
        riff_size = struct.unpack("<I", riff[4:8])[0]
        fmt: tuple[int, int, int] | None = None
        while True:
            head = f.read(8)
            if len(head) < 8:
                raise ValueError(msg("wav_no_data", name=path.name))
            chunk_id, chunk_size = head[:4], struct.unpack("<I", head[4:])[0]
            if chunk_id == b"data":
                break
            body = f.read(chunk_size + (chunk_size & 1))
            if chunk_id == b"fmt ":
                if len(body) < 16:
                    raise ValueError(msg("wav_bad_fmt", name=path.name))
                _tag, channels, rate, _byte_rate, align, _bits = struct.unpack("<HHIIHH", body[:16])
                fmt = (channels, rate, align)
        if fmt is None or min(fmt) <= 0:
            raise ValueError(msg("wav_no_fmt", name=path.name))
        channels, rate, align = fmt
        data_start = f.tell()
        frames = (size - data_start) // align
        data_len = frames * align
        if chunk_size != data_len or riff_size != size - 8:
            logger.warning("Recovery: rewriting the header of %s to match its data", path)
            f.seek(data_start - 4)
            f.write(struct.pack("<I", data_len))
            f.seek(4)
            f.write(struct.pack("<I", size - 8))
    return frames, rate, channels


def recover_metadata(session_dir: Path, wavs: list[Path]) -> None:
    frames_by_label: dict[str, int] = {}
    rate = channels = 0
    for wav in wavs:
        frames, rate, channels = repair_wav(wav)
        frames_by_label[wav.stem] = frames
    per_stream = {label: int(round(n * 1000 / rate)) for label, n in frames_by_label.items()}
    metadata = {
        "session_id": session_dir.name,
        "duration_ms": max(per_stream.values(), default=0),
        "duration_ms_per_stream": per_stream,
        "end_padding_ms": {label: 0 for label in per_stream},
        "sample_rate": rate,
        "channels": channels,
        "stream_labels": list(per_stream),
        "recovered": True,
    }
    target = session_dir / "metadata.json"
    tmp = target.with_name(target.name + ".tmp")
    tmp.write_text(json.dumps(metadata, indent=2), encoding="utf-8")
    tmp.chmod(0o600)
    os.replace(tmp, target)
    # Recovery may run on a folder an older version left with default modes.
    session_dir.chmod(0o700)


def _owned_by_live_process(session_dir: Path) -> bool:
    """True when another live process is still finalising: its pid is alive and metadata.json is fresh.

    Positive evidence only: the pid probe is not trusted on Windows, and an old metadata.json is a leftover.
    """
    if sys.platform == "win32":
        return False
    try:
        pid = json.loads((session_dir / RECORDING_MARKER).read_text(encoding="utf-8")).get("pid")
    except (OSError, ValueError, AttributeError):
        return False
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return False
    if pid == os.getpid() or not _pid_alive(pid):
        return False
    try:
        return time.time() - (session_dir / "metadata.json").stat().st_mtime < FINALISING_GRACE_S
    except OSError:
        return False


def recover_sessions(
    base: Path,
    enqueue: Callable[[Path, asyncio.AbstractEventLoop | None], None],
    loop: asyncio.AbstractEventLoop | None,
) -> None:
    """Requeue pending sessions and rebuild sessions a hard stop left without metadata.

    ``base`` is the sessions folder; ``enqueue`` puts a session on the transcription queue.
    """
    if not base.is_dir():
        return
    for session_dir in sorted(p for p in base.iterdir() if p.is_dir()):
        clear_marker(session_dir, REPORT_PENDING_MARKER)  # no report survives a restart
    for session_dir in sorted(p for p in base.iterdir() if p.is_dir()):
        if (session_dir / TRANSCRIPT_NAME).exists():
            continue
        if (session_dir / PENDING_MARKER).exists():
            logger.info("Recovery: %s was waiting for transcription, queued again", session_dir.name)
            enqueue(session_dir, loop)
            continue
        if not (session_dir / RECORDING_MARKER).exists():
            continue
        wavs = sorted(session_dir.glob("*.wav"))
        notes = (TRANSCRIPTION_FAILED_NAME, RECOVERY_FAILED_NAME)
        if (session_dir / "metadata.json").exists() and not any((session_dir / n).exists() for n in notes):
            # The stop finished the files but crashed before the pending marker: queue it now.
            if _owned_by_live_process(session_dir):
                logger.info("Recovery: skipped %s, another live process is still finalising it", session_dir.name)
                continue
            logger.info("Recovery: %s was finished but never queued, queued", session_dir.name)
            enqueue(session_dir, loop)
            if (session_dir / PENDING_MARKER).exists():
                clear_marker(session_dir, RECORDING_MARKER)
            else:  # the marker could not be written: keep .recording so the next start tries again
                logger.error("Recovery: no pending marker in %s; .recording stays", session_dir.name)
            continue
        names = ("metadata.json", *notes)
        # A recovery-failed.txt stops the retry at every start; remove the note to retry at the next start.
        if not wavs or any((session_dir / n).exists() for n in names):
            continue
        try:
            age_s = time.time() - max(w.stat().st_mtime for w in wavs)
            if age_s <= RECOVERY_MIN_AGE_S:
                logger.info("Recovery: skipped %s, audio changed %.0f s ago (live recording?)", session_dir.name, age_s)
                continue
            recover_metadata(session_dir, wavs)
        except (OSError, ValueError) as exc:
            logger.error("Recovery of %s failed: %s", session_dir.name, exc)
            write_note(session_dir / RECOVERY_FAILED_NAME, one_line_reason(exc))
            continue
        logger.info("Recovery: rebuilt metadata.json for %s, queued", session_dir.name)
        enqueue(session_dir, loop)
        if (session_dir / PENDING_MARKER).exists():
            clear_marker(session_dir, RECORDING_MARKER)
        else:  # the marker could not be written: keep .recording so the next start tries again
            logger.error("Recovery: no pending marker in %s; .recording stays", session_dir.name)
