"""A silent track never reaches the backend: whisper.cpp invents "Thank you." on silence."""

from __future__ import annotations

import asyncio
import logging
import wave
from pathlib import Path

import numpy as np
import pytest

from oncue.core.config import silent_track_peak_dbfs
from oncue.modules.transcriber.backends.base import NoSpeechError
from oncue.modules.transcriber.postcall import is_silent_wav, transcribe_session
from oncue.notetaker.transcribe_progress import TranscriptionProgress

_KEY = "TRANSCRIBE_SILENT_TRACK_PEAK_DBFS"


@pytest.fixture(autouse=True)
def _default_threshold(monkeypatch) -> None:
    monkeypatch.delenv(_KEY, raising=False)


def _wav(path: Path, peak: int, *, frames: int = 200_000) -> Path:
    """A 16-bit mono WAV that is zero except one sample at ``peak``, past the first chunk."""
    samples = np.zeros(frames, dtype="<i2")
    samples[frames - 10] = peak
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(16000)
        handle.writeframes(samples.tobytes())
    return path


class _HallucinatingBackend:
    def __init__(self) -> None:
        self.called: list[str] = []

    async def transcribe_file_segments(self, path: Path) -> list[dict]:
        self.called.append(path.stem)
        # An empty window cannot be measured, so the per-segment filter keeps it: these
        # tests are about the whole-track gate only.
        return [{"start": 0.0, "end": 0.0, "text": "Thank you."}]


def test_silent_track_is_not_sent_to_the_backend(tmp_path: Path) -> None:
    _wav(tmp_path / "prospect.wav", 0)
    _wav(tmp_path / "self.wav", 8000)
    backend = _HallucinatingBackend()
    progress = TranscriptionProgress("s1")

    transcript = asyncio.run(transcribe_session(tmp_path, backend, progress=progress))

    assert backend.called == ["self"]
    assert transcript.splitlines() == ["[00:00] JIJ: Thank you."]
    assert progress.snapshot()["fraction"] == 1.0


def test_skipped_last_track_still_completes_progress(tmp_path: Path) -> None:
    _wav(tmp_path / "prospect.wav", 8000)
    _wav(tmp_path / "self.wav", 0)
    progress = TranscriptionProgress("s1")

    asyncio.run(transcribe_session(tmp_path, _HallucinatingBackend(), progress=progress))

    assert progress.snapshot()["fraction"] == 1.0


@pytest.mark.parametrize("peak", [40, -40, -32768])  # 40 is about -58 dBFS
def test_quiet_but_real_track_is_transcribed(tmp_path: Path, peak: int) -> None:
    _wav(tmp_path / "prospect.wav", peak)
    backend = _HallucinatingBackend()

    asyncio.run(transcribe_session(tmp_path, backend))

    assert backend.called == ["prospect"]


def test_all_tracks_silent_raises_no_speech(tmp_path: Path) -> None:
    _wav(tmp_path / "prospect.wav", 0)
    _wav(tmp_path / "self.wav", 20)  # about -64 dBFS
    backend = _HallucinatingBackend()

    with pytest.raises(NoSpeechError, match="No speech in any track"):
        asyncio.run(transcribe_session(tmp_path, backend))
    assert backend.called == []


def test_threshold_from_env_decides(tmp_path: Path, monkeypatch) -> None:
    _wav(tmp_path / "self.wav", 40)
    monkeypatch.setenv(_KEY, "-50")

    with pytest.raises(NoSpeechError):
        asyncio.run(transcribe_session(tmp_path, _HallucinatingBackend()))


@pytest.mark.parametrize("content", [b"", b"RIFF", b"not a wav at all"])
def test_unreadable_track_is_not_judged_silent(tmp_path: Path, content: bytes) -> None:
    path = tmp_path / "self.wav"
    path.write_bytes(content)

    assert is_silent_wav(path, -60.0) is False


def test_missing_empty_and_truncated_tracks_are_not_judged_silent(tmp_path: Path) -> None:
    assert is_silent_wav(tmp_path / "gone.wav", -60.0) is False
    assert is_silent_wav(_wav_without_frames(tmp_path / "empty.wav"), -60.0) is False
    truncated = _wav(tmp_path / "cut.wav", 0, frames=1000)
    truncated.write_bytes(truncated.read_bytes()[:-500])
    assert is_silent_wav(truncated, -60.0) is False


def _wav_without_frames(path: Path) -> Path:
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(16000)
    return path


@pytest.mark.parametrize(("raw", "expected"), [(None, -60.0), ("  ", -60.0), ("-45.5", -45.5), ("0", 0.0)])
def test_threshold_values(monkeypatch, caplog, raw: str | None, expected: float) -> None:
    if raw is not None:
        monkeypatch.setenv(_KEY, raw)
    with caplog.at_level(logging.WARNING):
        assert silent_track_peak_dbfs() == expected
    assert caplog.records == []


@pytest.mark.parametrize("raw", ["loud", "nan", "inf", "-inf", "12"])
def test_invalid_threshold_falls_back_with_one_warning(monkeypatch, caplog, raw: str) -> None:
    monkeypatch.setenv(_KEY, raw)
    with caplog.at_level(logging.WARNING):
        assert silent_track_peak_dbfs() == -60.0
    assert len(caplog.records) == 1
    assert _KEY in caplog.records[0].getMessage()
