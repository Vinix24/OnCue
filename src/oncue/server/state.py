"""One shared state object for the notetaker and Live coach.

``AppState`` replaces the notetaker's ``_state`` dict and the hub's module globals
(``_latest_config``, ``_call_active``, ``_switching``). Rules, kept from today:

- ``lock`` (threading) guards every mutation of ``recording`` and of
  ``transcription.latest``. It is never held across an ``await``; the transcription
  worker thread takes it for ``latest``.
- ``coach`` is touched by the hub's synchronous functions in ``hub_core`` only.
"""

from __future__ import annotations

import asyncio
import queue
import threading
from dataclasses import dataclass, field
from typing import Any

from fastapi import WebSocket


@dataclass
class RecordingState:
    probing: bool = False
    engine: Any = None
    prompt_id: str | None = None
    starting: bool = False
    # Outstanding stops that took an engine out and are still finalising its session.
    # A count, not a flag: two clients can overlap a stop on one recording with a stop
    # on the next, and the first to finish must not clear the other's busy state.
    stopping: int = 0
    # Names of the recording folders still being finalised (stop, queue and report phase).
    finalizing: set[str] = field(default_factory=set)
    # Set while the notetaker hands over to Live coach: no recording may start until the exit.
    switching: bool = False
    broadcaster: asyncio.Task | None = None
    auto_stop_s: int | None = None
    # Q5 (plan 1.9): set once Live coach attached in this recording; only then the 10-minute question runs.
    coached: bool = False
    # {"reason": "silence"|"prospect_quiet", "asked_at", "deadline", "silence_s", "minutes",
    # "state": "pending"|"resolved"};
    # "silence" is asked once per recording, "prospect_quiet" again after another full quiet window.
    silence_prompt: dict[str, Any] | None = None
    silence_task: asyncio.Task | None = None
    silence_asked: bool = False  # survives a later "prospect_quiet" question that replaces the prompt
    silent_since: float | None = None  # monotonic start of the current all-tracks-silent stretch
    # Prospect-quiet trigger: the prospect track was audible once, quiet since ``prospect_quiet_since``
    # (monotonic), (the question is asked only while the microphone carries sound).
    prospect_heard: bool = False
    prospect_quiet_since: float | None = None
    # Read from the environment once at recording start (not per level snapshot).
    prospect_threshold_db: float = -50.0
    prospect_quiet_window_s: float = 0.0


@dataclass
class CoachState:
    config: dict[str, Any] | None = None
    call_active: bool = False
    # The idle switch (plan 1.5, #1): Live coach on, waiting for a recording. Guarded by the state lock
    # like call_active; never persisted. ``armed_config`` is what the next recording attaches with.
    armed: bool = False
    armed_config: dict[str, Any] | None = None
    # Why the last arm was cleared without attaching (plan 1.5, #9 and #10); shown in /status and /ws.
    arm_reason: str | None = None
    # Session id of the recording the layer is attached to (the demo uses its own id); None while off.
    session: str | None = None


@dataclass
class TranscriptionState:
    jobs: queue.Queue = field(default_factory=queue.Queue)
    worker: dict = field(default_factory=lambda: {"thread": None})
    # Latest finished transcription: {"session", "status": "ready"|"failed", "reason"}.
    latest: dict | None = None
    progress: Any = None
    # The job in hand waits for the speech model; its session keeps .transcribe-pending.
    waiting_for_model: bool = False


@dataclass
class AppState:
    lock: threading.Lock = field(default_factory=threading.Lock)
    recording: RecordingState = field(default_factory=RecordingState)
    coach: CoachState = field(default_factory=CoachState)
    transcription: TranscriptionState = field(default_factory=TranscriptionState)
    clients: set[WebSocket] = field(default_factory=set)  # notetaker /ws clients
    # Set once at shutdown: every websocket action is refused from then on.
    closing: bool = False
    # False when the detector extra is not installed: Live coach cannot run (default Windows install).
    coach_available: bool = True


def coach_status(state: AppState) -> dict[str, Any]:
    """The ``coach`` field of ``/status``, ``/api/config`` and the ``/ws`` state message."""
    with state.lock:
        session = state.coach.session
        status: dict[str, Any] = {
            "on": session is not None,
            "armed": state.coach.armed,
            "session": session,
            "arm_reason": state.coach.arm_reason,
        }
        if not state.coach_available:
            status["available"] = False  # the key appears only when the extra is missing
        return status


_STATE: AppState | None = None
_STATE_GUARD = threading.Lock()


def get_state() -> AppState:
    global _STATE
    with _STATE_GUARD:
        if _STATE is None:
            _STATE = AppState()
        return _STATE


def reset_state_for_tests() -> None:
    """Give the singleton a clean slate in place, so holders of ``get_state()`` stay valid.

    The lock and the client set keep their identity (callers bind them once); everything
    else is replaced.
    """
    state = get_state()
    state.recording = RecordingState()
    state.coach = CoachState()
    state.transcription = TranscriptionState()
    state.clients.clear()
    state.closing = False
