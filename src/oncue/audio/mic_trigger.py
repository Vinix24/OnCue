"""Microphone observations adapted to RuntimeAutostartMonitor's DetectFn contract.

Poll once immediately before each monitor tick. Pass detect_video and
detect_telephony as its detectors, with both monitor debounce counts set to 1:
this adapter debounces in seconds. No server wiring or consent decisions live here.
"""

from __future__ import annotations

import logging
import math
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from oncue.audio.mic_usage import MicUsageOk, MicUsageResult, MicUser, read_mic_users
from oncue.core.notetaker_autostart import CallApp, identify_call_apps, process_name_for_pid

logger = logging.getLogger(__name__)
_BROWSERS = frozenset({"Safari", "Chrome", "Firefox", "Edge", "Arc", "Brave"})


class MicObservationError(RuntimeError):
    """No successful current read; the monitor must not refresh observation age."""


@dataclass(frozen=True)
class MicTriggerEvent:
    kind: Literal["started", "ended"]
    app: str
    source: str  # video, browser or phone; independent of the monitor's two channels


class MicTrigger:
    """One call at a time, in CALL_APPS order; it ends once all call apps release the mic.

    Reader failures emit no transitions, pause debounce time and log once per
    outage. Detector callbacks raise MicObservationError until the next successful
    poll, so the monitor retains ownership of stale-prompt expiry.
    """

    def __init__(
        self, *, start_debounce_s: float, release_debounce_s: float,
        reader: Callable[[], MicUsageResult] = read_mic_users,
        clock: Callable[[], float] = time.monotonic,
        name_for_pid: Callable[[int], str] = process_name_for_pid,
        browser_label: Callable[[str], str | None] | None = None,
    ) -> None:
        if any(not math.isfinite(v) or v < 0 for v in (start_debounce_s, release_debounce_s)):
            raise ValueError("debounce durations must be finite and non-negative")
        self._start_s, self._release_s = start_debounce_s, release_debounce_s
        self._reader, self._clock, self._name_for_pid = reader, clock, name_for_pid
        self._active: CallApp | None = None
        self._candidate: CallApp | None = None
        self._since = 0.0
        self._last_ok: float | None = None
        self._error: str | None = "no microphone observation"
        self._error_logged = False
        self._browser_label = browser_label
        self._label: str | None = None  # a better name for the active browser call; never a decision

    def poll(self) -> list[MicTriggerEvent]:
        """Read once; emit a start/end only after successful, stable observations."""
        try:
            result = self._reader()
            if not isinstance(result, MicUsageOk):
                raise MicObservationError(getattr(result, "reason", "invalid microphone observation"))
            if not isinstance(result.users, tuple) or any(
                not isinstance(u, MicUser) or type(u.pid) is not int or u.pid <= 0
                or not isinstance(u.bundle_id, str) for u in result.users
            ):
                raise MicObservationError("invalid microphone users")
            apps = identify_call_apps(result.users, name_for_pid=self._name_for_pid)
        except Exception as exc:
            self._error = f"{type(exc).__name__}: {exc}"
            if not self._error_logged:
                logger.warning("Microphone trigger: %s; no change.", " ".join(self._error.splitlines()))
                self._error_logged = True
            return []

        now = self._clock()
        if self._error is not None and self._last_ok is not None:
            self._since += now - self._last_ok  # unread time cannot establish use or release
        self._error, self._error_logged, self._last_ok = None, False, now
        if self._active is not None:
            candidate = self._active if apps else None
        else:
            candidate = apps[0] if apps else None
        if candidate != self._candidate:
            self._candidate, self._since = candidate, now
        if self._active is None and candidate is not None and now - self._since >= self._start_s:
            self._active = candidate
            kind, app = "started", candidate
            self._label = self._name_browser_call(candidate)
        elif self._active is not None and candidate is None and now - self._since >= self._release_s:
            kind, app = "ended", self._active
            self._active = None
        else:
            return []
        source = "browser" if app.name in _BROWSERS else app.source
        name = self._label or app.name
        if kind == "ended":
            self._label = None
        return [MicTriggerEvent(kind, name, source)]

    def _name_browser_call(self, app: CallApp) -> str | None:
        """The optional service name for a browser call; any failure keeps the browser's name."""
        if self._browser_label is None or app.name not in _BROWSERS:
            return None
        try:
            return self._browser_label(app.name) or None
        except Exception:  # vnx-silent-except: naming is optional and must never stop the prompt
            logger.warning("Microphone trigger: naming the browser call failed.", exc_info=True)
            return None

    def detect_video(self, candidates: tuple[str, ...]) -> tuple[str | None, int | None, list[str]]:
        """DetectFn for video and browser calls; uses the shared poll, not process presence."""
        return self._detect(phone=False)

    def detect_telephony(self, candidates: tuple[str, ...]) -> tuple[str | None, int | None, list[str]]:
        """DetectFn for phone calls. Both callbacks raise on a failed or missing poll."""
        return self._detect(phone=True)

    def _detect(self, *, phone: bool) -> tuple[str | None, int | None, list[str]]:
        if self._error is not None:
            raise MicObservationError(self._error)
        app = self._active
        if app is None or (app.source == "phone") != phone:
            return None, None, []
        name = self._label or app.name
        return name, None, [name]
