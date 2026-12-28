"""Sniff an audio file's real format and convert mp3/m4a to the import WAV with macOS ``afconvert``."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

NEEDS_MAC = "needs_mac"
UNDECODABLE = "undecodable"
CONVERSION_TIMEOUT = "conversion_timeout"

# ISO base media brands that mean "audio only" (m4a, m4b, plain mp4 audio, QuickTime audio)
_M4A_BRANDS = frozenset({b"M4A ", b"M4B ", b"M4P ", b"mp41", b"mp42", b"isom", b"iso2", b"iso4", b"iso5", b"iso6",
                         b"dash", b"MSNV", b"F4A ", b"qt  "})
_HEADER_BYTES = 12


class AudioConvertError(Exception):
    """A conversion failure; ``reason`` is a short machine-readable code, never converter output."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def sniff_format(path: Path) -> str | None:
    """``"wav"``, ``"mp3"``, ``"m4a"`` or ``None``, from the first bytes only (never name or content type)."""
    with open(path, "rb") as handle:
        head = handle.read(_HEADER_BYTES)
    if len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WAVE":
        return "wav"
    if head[:3] == b"ID3":
        return "mp3"
    # MPEG audio frame sync: 11 set bits, a real MPEG version (not 01) and a real layer (not 00, which is ADTS AAC)
    if len(head) >= 2 and head[0] == 0xFF and head[1] & 0xE0 == 0xE0 and (head[1] >> 3) & 3 != 1 \
            and (head[1] >> 1) & 3 != 0:
        return "mp3"
    if len(head) >= 12 and head[4:8] == b"ftyp" and head[8:12] in _M4A_BRANDS:
        return "m4a"
    return None


def convert_to_import_wav(src: Path, dst: Path, timeout_s: int) -> None:
    """Convert ``src`` to 16 kHz, 16-bit, mono WAV at ``dst`` (created owner-only before afconvert writes to it).

    Raises ``AudioConvertError`` with reason ``needs_mac``, ``undecodable`` or ``conversion_timeout``;
    on any failure ``dst`` is removed.
    """
    afconvert = shutil.which("afconvert") if sys.platform == "darwin" else None
    if afconvert is None:
        raise AudioConvertError(NEEDS_MAC)
    os.close(os.open(dst, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
    ok = False
    try:
        try:
            result = subprocess.run(
                [afconvert, "-f", "WAVE", "-d", "LEI16@16000", "-c", "1", str(src), str(dst)],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout_s, check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise AudioConvertError(CONVERSION_TIMEOUT) from exc
        except OSError as exc:
            raise AudioConvertError(NEEDS_MAC) from exc
        if result.returncode != 0:
            raise AudioConvertError(UNDECODABLE)
        ok = True
    finally:
        if not ok:
            dst.unlink(missing_ok=True)
