"""Post-call batch transcription: turn a recorded session into a labeled transcript.

The live copilot uses whisper.cpp for low-latency streaming; this module is the
opposite end. It takes a finished recording (the two WAV tracks the recorder
writes per session: one per speaker) and produces one time-ordered, speaker-
labeled transcript, fast, via the Parakeet batch backend. That transcript is the
input the ``gespreksanalyse`` skill wants.

The heavy lifting (chunked decode to avoid Metal-OOM on long calls) lives in
``ParakeetMlxBackend``; this module only orchestrates and merges. The merge/format
helpers are pure and unit-tested; ``transcribe_session`` is the async glue.
"""

from __future__ import annotations

import logging
import math
import re
import wave
from pathlib import Path
from typing import Protocol

import numpy as np

from oncue.audio.levels import rms_dbfs
from oncue.core.config import AutoStopConfig, silent_track_peak_dbfs
from oncue.core.speaker_bleed import BleedSegment, drop_speaker_bleed
from oncue.modules.transcriber.backends.base import NoSpeechError
from oncue.notetaker.transcribe_progress import TranscriptionProgress, wav_seconds

logger = logging.getLogger(__name__)

# Map recorder WAV stems (see AudioRecorder / record_call.py) to display labels.
DEFAULT_LABELS = {
    "prospect": "PROSPECT",
    "self": "JIJ",
    "system": "PROSPECT",
    "mic": "JIJ",
}
_MIC_CHANNELS = ("self", "mic")
_SYSTEM_CHANNELS = ("prospect", "system")


# whisper.cpp prints silence and non-speech as "***", "[BLANK_AUDIO]", "[MUSIC]" or
# "(stilte)". Bracket groups without digits are markers; "(3)" is real text.
_MARKER_RE = re.compile(r"\[[^\]\d]*\]|\([^)\d]*\)")
_PEAK_CHUNK_FRAMES = 65536
_INT16_FULL_SCALE = 32768
_QUIET_CHUNK_SECONDS = 0.1


def is_silent_wav(path: Path, threshold_dbfs: float) -> bool:
    """True only when every sample of a 16-bit WAV was read and peaks below ``threshold_dbfs``.

    whisper.cpp invents text ("Thank you.") on digital silence, so such a track
    must not reach it. Anything that cannot be measured (unreadable, not 16-bit,
    no frames, shorter than its header says) is not silent: the backend decides.
    """
    limit = _INT16_FULL_SCALE * 10 ** (threshold_dbfs / 20)
    try:
        with wave.open(str(path), "rb") as handle:
            if handle.getsampwidth() != 2:
                return False
            expected = handle.getnframes() * handle.getnchannels()
            read = 0
            while data := handle.readframes(_PEAK_CHUNK_FRAMES):
                samples = np.frombuffer(data, dtype="<i2", count=len(data) // 2)
                read += samples.size
                # int32: abs(-32768) does not fit in int16.
                if samples.size and np.abs(samples.astype(np.int32)).max() >= limit:
                    return False
    except (wave.Error, EOFError, OSError) as exc:
        logger.warning("Cannot measure the level of %s (%s); transcribing it", path.name, exc)
        return False
    return expected > 0 and read == expected


def _quiet_level_dbfs() -> float | None:
    """The recorder's "quiet" level for the other side; ``None`` when the settings are unusable."""
    try:
        level = AutoStopConfig.from_env().prospect_db
    except ValueError as exc:
        logger.warning("Unusable RECORDER_AUTOSTOP setting (%s); quiet segments are kept", exc)
        return None
    # NaN or a level above full scale would call every segment quiet.
    if math.isfinite(level) and level <= 0:
        return level
    logger.warning("Unusable RECORDER_AUTOSTOP_PROSPECT_DB %s; quiet segments are kept", level)
    return None


def _window_is_quiet(handle: wave.Wave_read, segment: dict, level_dbfs: float) -> bool:
    """True only when the whole window was read and no 100 ms chunk reaches ``level_dbfs``."""
    try:
        start = float(segment["start"])
        end = float(segment["end"])
    except (KeyError, TypeError, ValueError):
        return False
    if not (math.isfinite(start) and math.isfinite(end) and 0 <= start < end):
        return False
    rate = handle.getframerate()
    first = int(start * rate)
    remaining = min(math.ceil(end * rate), handle.getnframes()) - first
    if remaining <= 0:
        return False
    chunk = max(1, int(rate * _QUIET_CHUNK_SECONDS))
    handle.setpos(first)
    while remaining > 0:
        wanted = min(chunk, remaining)
        data = handle.readframes(wanted)
        if len(data) != wanted * handle.getnchannels() * handle.getsampwidth():
            return False
        if rms_dbfs(np.frombuffer(data, dtype="<i2") / _INT16_FULL_SCALE) >= level_dbfs:
            return False
        remaining -= wanted
    return True


def drop_quiet_segments(path: Path, segments: list[dict]) -> list[dict]:
    """Drop the other side's segments whose own window stays below the recorder's quiet level.

    whisper.cpp invents text ("Thank you.") on a long quiet stretch of a track that
    has speech elsewhere. Only the system-audio track is filtered: soft speech on the
    microphone can sit below its quiet level, and the user's own words must not be
    lost. A segment that cannot be measured is kept.
    """
    if path.stem not in _SYSTEM_CHANNELS:
        return segments
    level = _quiet_level_dbfs()
    if level is None:
        return segments
    kept: list[dict] = []
    try:
        with wave.open(str(path), "rb") as handle:
            if handle.getsampwidth() != 2:
                return segments
            for segment in segments:
                try:
                    quiet = _window_is_quiet(handle, segment, level)
                except (wave.Error, EOFError, OSError) as exc:
                    logger.warning("Cannot measure a segment of %s (%s); keeping it", path.name, exc)
                    quiet = False
                if not quiet:
                    kept.append(segment)
    except (wave.Error, EOFError, OSError) as exc:
        logger.warning("Cannot measure the segments of %s (%s); keeping them", path.name, exc)
        return segments
    logger.info("Track %s: dropped %d quiet segment(s)", path.stem, len(segments) - len(kept))
    return kept


def has_words(text: str) -> bool:
    """True when the segment holds at least one letter or digit outside a marker.

    ``***``, ``...``, ``[BLANK_AUDIO]`` and ``(stilte)`` carry no words. Text that
    merely contains an asterisk or a marker next to real words is kept as is.
    """
    return any(ch.isalnum() for ch in _MARKER_RE.sub(" ", text))


class _SegmentBackend(Protocol):
    async def transcribe_file_segments(self, path: Path) -> list[dict]: ...


def merge_labeled_segments(channels: dict[str, list[dict]]) -> list[dict]:
    """Interleave per-channel segments into one time-ordered dialogue.

    ``channels`` maps a channel label (WAV stem) to its ``[{start, end, text}]``
    segments. Returns ``[{start, label, text}]`` sorted by start time (stable, so
    equal-start segments keep channel insertion order). Segments without words
    (empty, ``***``, ``[BLANK_AUDIO]``) drop, and so do microphone lines that are
    loudspeaker echo of the system channel (``speaker_bleed``).
    """
    merged: list[dict] = []
    bleed: list[BleedSegment] = []
    for label, segments in channels.items():
        for seg in segments:
            text = str(seg.get("text", "")).strip()
            if not has_words(text):
                continue
            start = float(seg.get("start", 0.0) or 0.0)
            end = float(seg.get("end", start) or start)
            entry = {"start": start, "label": label, "text": text}
            merged.append(entry)
            bleed.append(BleedSegment(label, round(start * 1000), round(end * 1000), text, entry))
    mic_label = next((c for c in _MIC_CHANNELS if c in channels), None)
    system_label = next((c for c in _SYSTEM_CHANNELS if c in channels), None)
    if mic_label and system_label:
        # The segments here are in seconds; the echo filter works in milliseconds.
        kept = {id(b.source) for b in drop_speaker_bleed(bleed, mic_label, system_label).kept}
        merged = [m for m in merged if id(m) in kept]
    merged.sort(key=lambda m: m["start"])
    return merged


def format_transcript(
    merged: list[dict],
    label_map: dict[str, str] | None = None,
    *,
    markers: list[float] | None = None,
    marker_label: str = "Marker",
    notes: list[tuple[float, str]] | None = None,
) -> str:
    """Render merged segments as ``[MM:SS] LABEL: text`` lines.

    ``markers`` (seconds of recording time) become their own ``"<label> MM:SS"``
    line before the first segment starting at or after the marker; markers after
    the last segment go at the end. ``notes`` (``(seconds, text)``) are placed the
    same way and render as ``[MM:SS] (text)``. Without either the output is unchanged.
    """
    label_map = label_map or {}
    pending = sorted(
        [(t, f"{marker_label} {_fmt_ts(t)}") for t in markers or []]
        + [(t, f"[{_fmt_ts(t)}] ({text})") for t, text in notes or []],
        key=lambda item: item[0],
    )
    lines: list[str] = []
    for m in merged:
        while pending and pending[0][0] <= m["start"]:
            lines.append(pending.pop(0)[1])
        lines.append(f"[{_fmt_ts(m['start'])}] {label_map.get(m['label'], m['label'])}: {m['text']}")
    lines.extend(line for _t, line in pending)
    return "\n".join(lines) + ("\n" if lines else "")


def _fmt_ts(seconds: float) -> str:
    total = int(seconds)
    return f"{total // 60:02d}:{total % 60:02d}"


async def transcribe_session(
    session_dir: str | Path,
    backend: _SegmentBackend,
    *,
    label_map: dict[str, str] | None = None,
    markers: list[float] | None = None,
    marker_label: str = "Marker",
    notes: list[tuple[float, str]] | None = None,
    progress: TranscriptionProgress | None = None,
) -> str:
    """Transcribe every WAV in a recorder session dir into one labeled transcript.

    One WAV per speaker (``prospect.wav``, ``self.wav``); each is decoded to
    timestamped segments and interleaved by time. Returns the formatted transcript.

    A track whose peak stays below ``TRANSCRIBE_SILENT_TRACK_PEAK_DBFS`` counts as
    silent and never reaches the backend. Of the other side's track, the segments on a
    quiet stretch are dropped (``drop_quiet_segments``); a track that loses all its
    segments that way counts as silent too.

    A track that decoded fine but holds no speech (a muted microphone, no system
    audio) raises ``NoSpeechError`` from the backend; that track simply contributes
    no segments and the other track still produces a transcript. Only when every
    track is silent does the session itself raise ``NoSpeechError``, so a fully
    silent recording still ends without a transcript. Any other exception (failed
    decode, non-zero exit, API error, malformed response) propagates unchanged.
    """
    session_dir = Path(session_dir)
    channels: dict[str, list[dict]] = {}
    wavs = sorted(session_dir.glob("*.wav"))
    silent_tracks = 0
    threshold_dbfs = silent_track_peak_dbfs()
    if progress is not None:
        progress.set_tracks([wav_seconds(wav) for wav in wavs])
    for index, wav in enumerate(wavs):
        extra = {}
        if progress is not None and getattr(backend, "supports_progress", False):
            extra["on_progress"] = lambda fraction, i=index: progress.track_fraction(i, fraction)
        if is_silent_wav(wav, threshold_dbfs):
            silent_tracks += 1
            logger.info("Track %s peaks below %s dBFS; not transcribed", wav.stem, threshold_dbfs)
        else:
            try:
                segments = await backend.transcribe_file_segments(wav, **extra)
                channels[wav.stem] = drop_quiet_segments(wav, segments)
                if segments and not channels[wav.stem]:
                    silent_tracks += 1
            except NoSpeechError:
                silent_tracks += 1
                logger.info("Track %s holds no speech; contributing no segments", wav.stem)
        if progress is not None:
            progress.track_done(index)
    if wavs and silent_tracks == len(wavs):
        raise NoSpeechError(f"No speech in any track of {session_dir}; the recording may be silent.")
    merged = merge_labeled_segments(channels)
    return format_transcript(
        merged, label_map or DEFAULT_LABELS, markers=markers, marker_label=marker_label, notes=notes
    )
