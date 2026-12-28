"""Mix a session's mono tracks into one file for download: a WAV, or an .m4a where macOS can make one.

Tracks written by the recorder already start with their leading silence (a stream that came up late
gets zero frames up to its start, see ``RecorderEngine._retry_failed_streams``), so the tracks line up
sample for sample and ``late_start_ms`` in the metadata needs no extra offset here.
"""

import logging
import shutil
import subprocess
import sys
import wave
from collections.abc import Sequence
from pathlib import Path

import numpy as np

logger = logging.getLogger(__name__)

SAMPLE_RATE = 16000
BLOCK_FRAMES = SAMPLE_RATE  # one second per block: memory stays flat whatever the length
AFCONVERT_TIMEOUT_S = 120


class AudioExportError(Exception):
    """A track that is not the 16 kHz, 16-bit mono WAV the recorder writes, or cannot be read."""


def _open_track(path: Path) -> wave.Wave_read:
    try:
        track = wave.open(str(path), "rb")
    except (wave.Error, EOFError, OSError) as exc:
        raise AudioExportError("track unreadable") from exc
    if (track.getnchannels(), track.getsampwidth(), track.getframerate()) != (1, 2, SAMPLE_RATE):
        track.close()
        raise AudioExportError("track format unsupported")
    return track


def mix_tracks(tracks: Sequence[Path], dst: Path) -> None:
    """Write the sample-wise sum of ``tracks`` to ``dst``, clipped to int16.

    A shorter track ends in the others alone.
    """
    opened: list[wave.Wave_read] = []
    try:
        for path in tracks:
            opened.append(_open_track(path))
        with wave.open(str(dst), "wb") as out:
            out.setnchannels(1)
            out.setsampwidth(2)
            out.setframerate(SAMPLE_RATE)
            while True:
                mixed: np.ndarray | None = None
                for track in opened:
                    try:
                        raw = track.readframes(BLOCK_FRAMES)
                    except (wave.Error, EOFError, OSError) as exc:
                        raise AudioExportError("track unreadable") from exc
                    # Whole samples only: a header that claims more than the file holds ends at the data.
                    block = np.frombuffer(raw[: len(raw) // 2 * 2], dtype="<i2").astype(np.int32)
                    if mixed is None:
                        mixed = block
                    elif len(block) > len(mixed):
                        block[: len(mixed)] += mixed
                        mixed = block
                    else:
                        mixed[: len(block)] += block
                if mixed is None or len(mixed) == 0:
                    break
                out.writeframes(np.clip(mixed, -32768, 32767).astype("<i2").tobytes())
    except (wave.Error, OSError) as exc:
        raise AudioExportError("mix could not be written") from exc
    finally:
        for track in opened:
            track.close()


def _afconvert_path() -> str | None:
    return shutil.which("afconvert") if sys.platform == "darwin" else None


def to_m4a(wav: Path, dst: Path, session_id: str) -> bool:
    """AAC in an .m4a at ``dst`` via ``afconvert``; False (and ``dst`` gone) when it is missing, fails or times out."""
    afconvert = _afconvert_path()
    if afconvert is None:
        return False
    try:
        result = subprocess.run(
            [afconvert, "-f", "m4af", "-d", "aac", str(wav), str(dst)],
            capture_output=True, timeout=AFCONVERT_TIMEOUT_S, check=False,
        )
        reason = "" if result.returncode == 0 else "afconvert failed"
    except subprocess.TimeoutExpired:
        reason = "afconvert timed out"
    except OSError:
        reason = "afconvert not runnable"
    if reason or not dst.is_file() or dst.stat().st_size == 0:
        logger.warning("audio export %s: %s, sending WAV", session_id, reason or "afconvert wrote nothing")
        dst.unlink(missing_ok=True)
        return False
    return True
