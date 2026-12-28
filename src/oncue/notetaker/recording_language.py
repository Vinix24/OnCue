"""One transcription language per recording, for calls without a language choice (OI-142).

Left on ``auto``, whisper.cpp detects per 30-second window and translates a weak
track into English. So the language is detected once, on a few windows of the
user's own microphone track, and then used for every track.
"""

from __future__ import annotations

import logging
import os
import tempfile
import wave
from collections import Counter
from collections.abc import Callable
from pathlib import Path

import numpy as np

from oncue.core.config import SUPPORTED_CALL_LANGUAGES, default_call_language, load_env, user_call_language

logger = logging.getLogger("oncue.record_server")

_MIC_TRACKS = ("self", "mic")
_WINDOW_SECONDS = 30
_MAX_SAMPLES = 5
# A window carries sound when this many 100 ms blocks reach the RMS floor (full scale 1.0).
_SOUND_RMS = 0.004
_MIN_SOUND_BLOCKS = 20


def chosen_language() -> str:
    """The user's language choice; empty means detect."""
    load_env()
    choice = (os.getenv("WHISPER_LANGUAGE") or user_call_language() or "").strip().lower()
    return "" if choice == "auto" else choice


def recording_language(session_dir: Path, build_backend: Callable) -> str:
    """The language to transcribe every track of ``session_dir`` with; logs how it was decided."""
    language = chosen_language()
    if language:
        how = "user choice"
    else:
        language, how = _detect(session_dir, build_backend)
    logger.info("Recording language for %s: %s (%s)", session_dir.name, language, how)
    return language


def _detect(session_dir: Path, build_backend: Callable) -> tuple[str, str]:
    default = default_call_language()
    probe = build_backend()
    detect = getattr(probe, "detect_language", None)
    if detect is None:
        return default, f"default: {type(probe).__name__} has no language detection"
    # Microphone first: the user's own voice and the clearest audio.
    tracks = sorted(session_dir.glob("*.wav"), key=lambda p: (p.stem not in _MIC_TRACKS, p.name))
    with tempfile.TemporaryDirectory() as tmp:
        for track in tracks:
            try:
                samples = _write_samples(track, Path(tmp))
            except (OSError, EOFError, ValueError, wave.Error) as exc:
                logger.warning("Could not sample %s for language detection: %s", track.name, exc)
                continue
            if not samples:
                continue
            votes = Counter()
            for sample in samples:
                try:
                    answer = detect(sample)
                except Exception as exc:  # a failed detection is no answer, never a failed transcription
                    logger.warning("Language detection failed on %s: %s", track.name, exc)
                    continue
                if answer:
                    votes[answer] += 1
            ranked = votes.most_common(2)
            tie = len(ranked) == 2 and ranked[0][1] == ranked[1][1]
            if ranked and not tie and ranked[0][0] in SUPPORTED_CALL_LANGUAGES:
                return ranked[0][0], f"detected on {track.name}, votes {dict(votes)}"
            return default, f"default: no usable detection on {track.name}, votes {dict(votes)}"
    return default, "default: no track with usable sound"


def _write_samples(track: Path, target_dir: Path) -> list[Path]:
    """Up to five windows with sound, spread over the track, each as its own WAV."""
    with wave.open(str(track), "rb") as source:
        if source.getsampwidth() != 2:
            raise ValueError(f"expected 16-bit audio, got {source.getsampwidth() * 8}-bit")
        params = source.getparams()
        window = params.framerate * _WINDOW_SECONDS
        block = params.framerate // 10 * params.nchannels
        with_sound: list[int] = []
        for start in range(0, params.nframes, window):
            pcm = np.frombuffer(source.readframes(window), dtype=np.int16).astype(np.float32) / 32768.0
            if _sound_blocks(pcm, block) >= _MIN_SOUND_BLOCKS:
                with_sound.append(start)
        picks = min(_MAX_SAMPLES, len(with_sound))
        paths: list[Path] = []
        for i in range(picks):
            source.setpos(with_sound[(2 * i + 1) * len(with_sound) // (2 * picks)])
            path = target_dir / f"{track.stem}.{i}.wav"
            with wave.open(str(path), "wb") as sample:
                sample.setparams(params)
                sample.writeframes(source.readframes(window))
            paths.append(path)
    return paths


def _sound_blocks(pcm: np.ndarray, block: int) -> int:
    count = len(pcm) // block
    if not count:
        return 0
    rms = np.sqrt(np.mean(pcm[: count * block].reshape(count, block) ** 2, axis=1))
    return int(np.sum(rms >= _SOUND_RMS))
