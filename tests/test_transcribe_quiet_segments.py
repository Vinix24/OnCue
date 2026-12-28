"""Segments on a quiet stretch inside a track drop: whisper invents "Thank you." there (OI-143)."""

from __future__ import annotations

import asyncio
import logging
import wave
from pathlib import Path

import numpy as np
import pytest

from oncue.modules.transcriber.backends.base import NoSpeechError
from oncue.modules.transcriber.postcall import transcribe_session

_RATE = 16000


@pytest.fixture(autouse=True)
def _default_levels(monkeypatch) -> None:
    for key in (
        "TRANSCRIBE_SILENT_TRACK_PEAK_DBFS",
        "RECORDER_AUTOSTOP_SILENCE_SECONDS",
        "RECORDER_AUTOSTOP_PROSPECT_DB",
        "RECORDER_AUTOSTOP_SELF_DB",
    ):
        monkeypatch.delenv(key, raising=False)


def _wav(path: Path, seconds: float, *bursts: tuple[float, float, float]) -> Path:
    """Digital silence with constant-level ``(start, end, dBFS)`` bursts."""
    samples = np.zeros(int(seconds * _RATE), dtype="<i2")
    for start, end, dbfs in bursts:
        samples[int(start * _RATE) : int(end * _RATE)] = round(32768 * 10 ** (dbfs / 20))
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(_RATE)
        handle.writeframes(samples.tobytes())
    return path


class _Backend:
    def __init__(self, *segments: tuple[object, object, str]) -> None:
        self.segments = [{"start": s, "end": e, "text": t} for s, e, t in segments]

    async def transcribe_file_segments(self, path: Path) -> list[dict]:
        return self.segments


def _lines(session: Path, *segments: tuple[object, object, str]) -> list[str]:
    transcript = asyncio.run(transcribe_session(session, _Backend(*segments)))
    return [line.split(": ", 1)[1] for line in transcript.splitlines()]


def test_invented_lines_on_silence_drop(tmp_path: Path, caplog) -> None:
    _wav(tmp_path / "prospect.wav", 90, (0, 5, -20))

    with caplog.at_level(logging.INFO):
        lines = _lines(tmp_path, (0, 5, "Goedemorgen."), (30, 32, "Thank you."), (60, 62, "Thank you."))

    assert lines == ["Goedemorgen."]
    logged = [r.getMessage() for r in caplog.records if "quiet segment" in r.getMessage()]
    assert logged == ["Track prospect: dropped 2 quiet segment(s)"]


def test_one_loud_chunk_in_a_soft_window_keeps_the_segment(tmp_path: Path) -> None:
    _wav(tmp_path / "prospect.wav", 40, (0, 5, -20), (21.0, 21.1, -46))

    assert _lines(tmp_path, (20, 30, "zacht")) == ["zacht"]


@pytest.mark.parametrize(
    ("stem", "kept"),
    [("prospect", False), ("system", False), ("self", True), ("mic", True), ("other", True)],
)
def test_only_the_other_side_is_filtered(tmp_path: Path, stem: str, kept: bool) -> None:
    _wav(tmp_path / f"{stem}.wav", 20, (0, 5, -20), (10, 15, -55))

    assert _lines(tmp_path, (0, 5, "luid"), (10, 15, "zacht")) == (["luid", "zacht"] if kept else ["luid"])


def test_soft_microphone_speech_is_kept(tmp_path: Path) -> None:
    _wav(tmp_path / "self.wav", 20, (0, 5, -20), (10, 15, -45))

    assert _lines(tmp_path, (0, 5, "luid"), (10, 15, "zacht")) == ["luid", "zacht"]


def test_levels_come_from_the_recorder_settings(tmp_path: Path, monkeypatch) -> None:
    _wav(tmp_path / "prospect.wav", 20, (0, 5, -20), (10, 15, -45))
    monkeypatch.setenv("RECORDER_AUTOSTOP_PROSPECT_DB", "-44")

    assert _lines(tmp_path, (0, 5, "luid"), (10, 15, "zacht")) == ["luid"]


@pytest.mark.parametrize("raw", ["loud", "nan", "inf", "-inf", "3"])
def test_unusable_level_keeps_every_segment_and_warns(tmp_path: Path, monkeypatch, caplog, raw: str) -> None:
    _wav(tmp_path / "prospect.wav", 20, (0, 5, -20))
    monkeypatch.setenv("RECORDER_AUTOSTOP_PROSPECT_DB", raw)

    with caplog.at_level(logging.WARNING):
        assert _lines(tmp_path, (10, 15, "stil")) == ["stil"]
    assert any("quiet segments are kept" in r.getMessage() for r in caplog.records)


@pytest.mark.parametrize(
    ("start", "end"),
    [(30, 32), (None, 5), (10, None), ("x", 5), (float("nan"), 5), (10, float("inf")), (-1, 5), (12, 11)],
)
def test_segment_that_cannot_be_measured_is_kept(tmp_path: Path, start: object, end: object) -> None:
    _wav(tmp_path / "prospect.wav", 20, (0, 5, -20))
    backend = _Backend((start, end, "onbekend"))

    # The merge step has its own parsing of bad values; only the filter is under test here.
    from oncue.modules.transcriber.postcall import drop_quiet_segments

    assert drop_quiet_segments(tmp_path / "prospect.wav", backend.segments) == backend.segments


def test_window_past_the_end_is_clamped(tmp_path: Path) -> None:
    _wav(tmp_path / "prospect.wav", 20, (0, 5, -20))

    assert _lines(tmp_path, (0, 5, "luid"), (15, 45, "Thank you.")) == ["luid"]


def test_truncated_file_keeps_the_segment(tmp_path: Path) -> None:
    from oncue.modules.transcriber.postcall import drop_quiet_segments

    path = _wav(tmp_path / "prospect.wav", 20, (0, 5, -20))
    path.write_bytes(path.read_bytes()[: 44 + 12 * _RATE * 2])
    segments = [{"start": 10, "end": 15, "text": "half"}]

    assert drop_quiet_segments(path, segments) == segments


def test_unreadable_file_keeps_the_segments(tmp_path: Path) -> None:
    from oncue.modules.transcriber.postcall import drop_quiet_segments

    segments = [{"start": 0, "end": 1, "text": "x"}]
    (tmp_path / "prospect.wav").write_bytes(b"not a wav")

    assert drop_quiet_segments(tmp_path / "prospect.wav", segments) == segments
    assert drop_quiet_segments(tmp_path / "gone.wav", segments) == segments


def test_every_segment_quiet_raises_no_speech(tmp_path: Path) -> None:
    _wav(tmp_path / "prospect.wav", 40, (0, 1, -20))

    with pytest.raises(NoSpeechError, match="No speech in any track"):
        _lines(tmp_path, (30, 32, "Thank you."))
