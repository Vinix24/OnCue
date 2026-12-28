"""Transcription progress: whisper-cli progress lines, the two-track fraction, the estimate, the state."""

from __future__ import annotations

import asyncio
import stat
import wave
from pathlib import Path

import pytest

from oncue.core.config import TranscriberConfig
from oncue.modules.transcriber.backends.whisper_cpp_backend import WhisperCppBackend
from oncue.modules.transcriber.postcall import transcribe_session
from oncue.notetaker.transcribe_progress import (
    MIN_WORK_S,
    TranscriptionProgress,
    minutes_left,
    parse_progress_fraction,
    wav_seconds,
)
from oncue.server import transcription as server_transcription
from oncue.server.state import reset_state_for_tests
from tests.one_server import FakeBackend, build_one_server, jobs


@pytest.fixture
def server(tmp_path, monkeypatch):
    yield build_one_server(tmp_path, monkeypatch)
    reset_state_for_tests()


class Clock:
    now = 1000.0

    def __call__(self) -> float:
        return self.now


def _tracker(*durations: float) -> tuple[TranscriptionProgress, Clock]:
    clock = Clock()
    progress = TranscriptionProgress("s1", clock=clock)
    progress.set_tracks(list(durations))
    return progress, clock


def _wav(path: Path, seconds: int) -> Path:
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(8000)
        handle.writeframes(b"\x00\x10" * 8000 * seconds)
    return path


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("whisper_print_progress_callback: progress =   5%", 0.05),
        ("[00:00:00.000 --> 00:00:02.000]   hallo", None),
        ("whisper_print_progress_callback: progress = 140%", None),
    ],
)
def test_parse_progress_fraction(line: str, expected: float | None) -> None:
    assert parse_progress_fraction(line) == expected


def test_two_tracks_make_one_fraction_that_never_moves_back() -> None:
    progress, _ = _tracker(600, 300)
    progress.track_fraction(0, 0.5)
    assert progress.snapshot()["fraction"] == pytest.approx(300 / 900, abs=0.001)
    progress.track_done(0)
    progress.track_fraction(1, 0.5)
    assert progress.snapshot()["fraction"] == pytest.approx(750 / 900, abs=0.001)
    progress.track_fraction(1, 0.1)  # a lower report never moves the bar back
    assert progress.snapshot()["fraction"] == pytest.approx(750 / 900, abs=0.001)


def test_no_number_before_the_threshold_then_a_rate_based_estimate() -> None:
    progress, clock = _tracker(6000)  # 100 min of audio
    progress.track_fraction(0, 0.05)
    clock.now += MIN_WORK_S - 1
    assert progress.snapshot()["minutes_left"] is None
    clock.now += 1  # 20 s of work for 300 audio s: 15 audio s per wall s, 5700 s left = 380 s
    snap = progress.snapshot()
    assert snap["minutes_left"] == 6
    progress.track_fraction(0, 0.99)  # the last minute
    assert progress.snapshot()["minutes_left"] == 0
    assert [minutes_left(r) for r in (59.9, 89, 91)] == [0, 1, 2]


def test_unreadable_track_length_means_no_progress_at_all(tmp_path: Path) -> None:
    broken = tmp_path / "broken.wav"
    broken.write_bytes(b"not a wav")
    assert wav_seconds(broken) is None
    assert wav_seconds(_wav(tmp_path / "a.wav", 3)) == pytest.approx(3.0)
    progress, clock = _tracker(100)
    progress.set_tracks([100, wav_seconds(broken)])
    progress.track_done(0)
    clock.now += 60
    assert progress.snapshot() == {"session": "s1", "fraction": None, "minutes_left": None}


def _whisper_backend(tmp_path: Path, script: str) -> WhisperCppBackend:
    binary = tmp_path / "whisper-cli"
    binary.write_text(script, encoding="utf-8")
    binary.chmod(binary.stat().st_mode | stat.S_IXUSR)
    model = tmp_path / "model.bin"
    model.write_text("m", encoding="utf-8")
    config = TranscriberConfig(
        whisper_cpp_binary=str(binary),
        whisper_cpp_model_path=str(model),
        whisper_cpp_server_enabled=False,
        language="nl",
        vocabulary_enabled=False,
    )
    return WhisperCppBackend(config, temp_dir=tmp_path / "chunks")


_FAKE_CLI = """#!/bin/sh
case "$*" in *--print-progress*) ;; *) echo "no progress flag" >&2; exit 3;; esac
echo "whisper_print_progress_callback: progress =  10%" >&2
echo "whisper_print_progress_callback: progress =  55%" >&2
echo "[00:00:00.000 --> 00:00:02.000]   hallo"
echo "whisper_print_progress_callback: progress = 100%" >&2
"""


def test_whisper_cli_progress_lines_reach_the_callback_and_the_segments_still_parse(tmp_path: Path) -> None:
    backend = _whisper_backend(tmp_path, _FAKE_CLI)
    seen: list[float] = []
    segments = asyncio.run(backend.transcribe_file_segments(_wav(tmp_path / "x.wav", 1), seen.append))
    assert seen == [0.1, 0.55, 1.0]  # a real run ends at 100%
    assert segments == [{"start": 0.0, "end": 2.0, "text": "hallo"}]


    backend = _whisper_backend(tmp_path, "#!/bin/sh\necho boom >&2\nexit 2\n")
    with pytest.raises(RuntimeError, match=r"failed \(2\): boom"):
        asyncio.run(backend.transcribe_file_segments(_wav(tmp_path / "x.wav", 1), lambda _f: None))


class _ReportingBackend(FakeBackend):
    supports_progress = True

    def __init__(self, snapshots: list[dict], progress: TranscriptionProgress) -> None:
        segment = [{"start": 0, "end": 1, "text": "hi"}]
        super().__init__({"prospect": segment, "self": segment})
        self.snapshots, self.progress = snapshots, progress

    async def transcribe_file_segments(self, path: Path, on_progress=None) -> list[dict]:
        assert on_progress is not None
        on_progress(0.5)
        self.snapshots.append(self.progress.snapshot())
        return await super().transcribe_file_segments(path)


def test_transcribe_session_moves_the_fraction_over_both_tracks(tmp_path: Path) -> None:
    _wav(tmp_path / "prospect.wav", 60)
    _wav(tmp_path / "self.wav", 20)
    progress = TranscriptionProgress("s1")
    snapshots: list[dict] = []
    asyncio.run(transcribe_session(tmp_path, _ReportingBackend(snapshots, progress), progress=progress))
    # sorted tracks: prospect (60 s) first, then self (20 s)
    assert [s["fraction"] for s in snapshots] == [pytest.approx(0.375, abs=0.001), pytest.approx(0.875, abs=0.001)]
    assert progress.snapshot()["fraction"] == 1.0


def test_state_carries_the_running_job_and_clears_it_afterwards(server, monkeypatch, tmp_path: Path) -> None:
    session = tmp_path / "20261217-100000"
    session.mkdir()
    seen: list[dict | None] = []

    def fake(d: Path, progress=None) -> Path:
        progress.set_tracks([100.0])
        progress.track_fraction(0, 0.25)
        seen.append(server.runtime.state_message()["transcription_progress"])
        return d / "transcript.md"

    monkeypatch.setattr(server_transcription, "transcribe_session_dir", fake)
    monkeypatch.setattr(server.runtime.transcription, "_publish", lambda _loop: None)
    assert server.runtime.state_message()["transcription_progress"] is None
    jobs(server).put((session, None))
    server.runtime.transcription.run_job(session, None)
    assert seen == [{"session": "20261217-100000", "fraction": 0.25, "minutes_left": None}]
    assert server.runtime.state_message()["transcription_progress"] is None

    def boom(_d: Path, progress=None) -> Path:
        seen.append(progress.snapshot())  # a requeued job gets a new tracker, without the earlier numbers
        raise RuntimeError("whisper missing")

    monkeypatch.setattr(server_transcription, "transcribe_session_dir", boom)
    jobs(server).put((session, None))
    server.runtime.transcription.run_job(session, None)
    assert server.runtime.state_message()["transcription_progress"] is None
    assert seen[1] == {"session": "20261217-100000", "fraction": None, "minutes_left": None}
    assert server.state.transcription.latest["status"] == "failed"
