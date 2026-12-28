"""Progress of one post-call transcription; the time left comes from the rate measured in this run."""

from __future__ import annotations

import re
import threading
import time
import wave
from collections.abc import Callable
from pathlib import Path

MIN_WORK_S = 20.0
# whisper-cli with --print-progress writes "whisper_print_progress_callback: progress =  15%" to stderr.
_PROGRESS_LINE = re.compile(r"\bprogress\s*=\s*(\d{1,3})\s*%")


def parse_progress_fraction(line: str) -> float | None:
    """The 0..1 fraction of a whisper-cli progress line; ``None`` for any other line."""
    match = _PROGRESS_LINE.search(line)
    if match is None:
        return None
    percent = int(match.group(1))
    return percent / 100.0 if percent <= 100 else None


def wav_seconds(path: Path) -> float | None:
    """Duration of a WAV file; ``None`` when the header cannot be read (no estimate then)."""
    try:
        with wave.open(str(path), "rb") as handle:
            rate = handle.getframerate()
            return handle.getnframes() / rate if rate > 0 else None
    except (wave.Error, EOFError, OSError):
        return None


def minutes_left(remaining_s: float) -> int:
    """Whole minutes left; ``0`` means "less than a minute"."""
    if remaining_s < 60:
        return 0
    return int(remaining_s / 60 + 0.5)


class TranscriptionProgress:
    """Thread-safe progress of one session; the backend thread writes, the state message reads."""

    def __init__(
        self,
        session: str,
        *,
        clock: Callable[[], float] = time.monotonic,
        on_change: Callable[[], None] | None = None,
    ) -> None:
        self.session = session
        self._clock = clock
        self._started = clock()
        self._on_change = on_change
        self._lock = threading.Lock()
        self._durations: list[float] = []
        self._done = 0.0

    def set_tracks(self, durations: list[float | None]) -> None:
        """Track lengths in seconds; one unreadable length leaves the run without progress."""
        known = [d for d in durations if d is not None and d > 0]
        with self._lock:
            self._durations = known if len(known) == len(durations) else []
        self._changed()

    def track_fraction(self, index: int, fraction: float) -> None:
        self._advance(index, min(max(fraction, 0.0), 1.0))

    def track_done(self, index: int) -> None:
        self._advance(index, 1.0)

    def _advance(self, index: int, fraction: float) -> None:
        with self._lock:
            if not 0 <= index < len(self._durations):
                return
            done = sum(self._durations[:index]) + fraction * self._durations[index]
            self._done = max(self._done, done)  # never moves back
        self._changed()

    def _changed(self) -> None:
        if self._on_change is not None:
            self._on_change()

    def snapshot(self) -> dict:
        with self._lock:
            total, done = sum(self._durations), self._done
        if total <= 0:
            return {"session": self.session, "fraction": None, "minutes_left": None}
        elapsed = self._clock() - self._started
        left = None
        if elapsed >= MIN_WORK_S and done > 0:
            left = minutes_left((total - done) / (done / elapsed))
        return {"session": self.session, "fraction": round(done / total, 3), "minutes_left": left}
