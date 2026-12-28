"""Fan-out of the recording's audio to live consumers (plan een-server, section 1.4).

The notetaker's ``RecorderEngine`` publishes every frame it writes to the WAV, with the
same recording-time offset (ADR-002's one clock). Each consumer subscribes per label and
gets its own bounded queue: the recorder always wins, so a full queue drops its oldest
frame and counts it instead of blocking the pump.
"""

from __future__ import annotations

import queue
import threading
from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np

#: About 10 s of audio at 16 kHz and 1024-sample frames.
DEFAULT_QUEUE_FRAMES = 200


@dataclass(frozen=True)
class TimedFrame:
    data: np.ndarray
    #: Recording time of the first sample, in ms. Offsets skip pauses; a gap stays a gap.
    offset_ms: int


class FrameSubscription:
    """One consumer's view of one label. Implements the ``AudioStream`` protocol."""

    def __init__(self, bus: RecordingBus, label: str, consumer: str, queue_frames: int) -> None:
        self._bus = bus
        self.label = label
        self.consumer = consumer
        self._queue: queue.Queue[TimedFrame] = queue.Queue(maxsize=queue_frames)
        self.dropped_frames = 0

    def start(self) -> None:
        """No-op: the subscription receives frames from ``subscribe()`` on."""

    def stop(self) -> None:
        """Unsubscribe this subscription only; safe to call more than once."""
        self._bus._unsubscribe(self)

    def read(self) -> np.ndarray | None:
        frame = self.read_timed()
        return None if frame is None else frame.data

    def read_timed(self) -> TimedFrame | None:
        try:
            return self._queue.get_nowait()
        except queue.Empty:
            return None

    def _offer(self, frame: TimedFrame) -> None:
        """Called by the publisher only. Never blocks: a full queue drops its oldest frame."""
        try:
            self._queue.put_nowait(frame)
            return
        except queue.Full:
            pass
        try:
            self._queue.get_nowait()
        except queue.Empty:  # the consumer emptied it in between; nothing was dropped
            pass
        else:
            self.dropped_frames += 1
        try:
            self._queue.put_nowait(frame)
        except queue.Full:  # another publisher refilled it; this frame is the one lost
            self.dropped_frames += 1


class RecordingBus:
    def __init__(self, *, queue_frames: int = DEFAULT_QUEUE_FRAMES) -> None:
        if queue_frames < 1:
            raise ValueError(f"queue_frames must be at least 1, got {queue_frames}")
        self._queue_frames = queue_frames
        self._lock = threading.Lock()
        self._subscribers: list[FrameSubscription] = []
        self._closed = False

    def subscribe(self, label: str, *, consumer: str) -> FrameSubscription:
        if not label or not consumer:
            raise ValueError("a subscription needs a label and a consumer name")
        subscription = FrameSubscription(self, label, consumer, self._queue_frames)
        with self._lock:
            if self._closed:
                raise RuntimeError("the recording bus is closed")
            self._subscribers.append(subscription)
        return subscription

    def publish(self, label: str, frame: np.ndarray, offset_ms: int) -> None:
        """Hand ``frame`` to every subscription on ``label``. Never blocks, never logs."""
        with self._lock:
            targets = [s for s in self._subscribers if s.label == label]
        if not targets:
            return
        # Read-only view: the WAV writer still holds this buffer, a consumer must not change it.
        data = frame.view()
        data.flags.writeable = False
        timed = TimedFrame(data=data, offset_ms=int(offset_ms))
        for subscription in targets:
            subscription._offer(timed)

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._subscribers = []

    def _unsubscribe(self, subscription: FrameSubscription) -> None:
        with self._lock:
            self._subscribers = [s for s in self._subscribers if s is not subscription]


#: The labels a live consumer can be handed: one per side of the call.
SPEAKER_LABELS = ("self", "prospect")


def injected_speakers(streams: Sequence[FrameSubscription]) -> tuple[str, ...]:
    """The speaker of each injected subscription, in order (plan een-server, section 1.4).

    A module in injected mode hears only ``FrameSubscription``s: an empty list, another
    stream type, a label other than self/prospect or a label given twice is a programming
    error in the caller and raises ``ValueError`` before any audio is read.
    """
    if not streams:
        raise ValueError("injected mode needs at least one subscription")
    speakers: list[str] = []
    for stream in streams:
        if not isinstance(stream, FrameSubscription):
            raise ValueError(f"injected streams must be FrameSubscriptions, got {type(stream).__name__}")
        if stream.label not in SPEAKER_LABELS:
            raise ValueError(f"injected stream label must be self or prospect, got {stream.label!r}")
        if stream.label in speakers:
            raise ValueError(f"injected stream label {stream.label!r} given twice")
        speakers.append(stream.label)
    return tuple(speakers)
