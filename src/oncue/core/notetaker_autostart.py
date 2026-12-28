"""Decide when the notetaker should ask to record because an app uses the microphone.

The notetaker route (in the one server) is idle most of the day. On
macOS 14.2+ Core Audio tells which process captures input right now
(``oncue.audio.mic_usage``); this module turns that signal into at most
one question per call: "<App> is using your microphone. Record?".

It lives under ``src/`` so the one-recording server (ADR-005) can reuse it
unchanged. Rules (ADR-003, ADR-004, ADR-005): only a listed app that captures
input (a merely open app never does), only after :data:`DEBOUNCE_S` of use, the
question disappears on release, No suppresses until release, and Yes starts
through the caller's normal start path -- never silently.
"""

from __future__ import annotations

import logging
import subprocess
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from oncue.audio import mic_usage
from oncue.audio.mic_usage import MicUsageOk, MicUsageResult

logger = logging.getLogger(__name__)
DEBOUNCE_S = 2.0
ASKED = "asked"
CLEARED = "cleared"


@dataclass(frozen=True)
class CallApp:
    """A listed app. Bundle ids match exact or a helper prefix; executables the name or a helper variant."""

    name: str
    source: str  # "video" or "phone"
    bundle_ids: tuple[str, ...] = ()
    executables: tuple[str, ...] = ()


_PHONE_IDS = ("com.apple.FaceTime", "com.apple.avconferenced", "com.apple.telephonyutilities.callservicesd")
_SAFARI_IDS = ("com.apple.Safari", "com.apple.WebKit.WebContent", "com.apple.WebKit.GPU", "com.apple.WebKit.Networking")
_SAFARI_EXES = ("Safari", "com.apple.WebKit.WebContent", "com.apple.WebKit.GPU")

#: The whole app list; a measurement on a real Mac tunes only this tuple.
CALL_APPS: tuple[CallApp, ...] = (
    CallApp("Microsoft Teams", "video", ("com.microsoft.teams2", "com.microsoft.teams"), ("Microsoft Teams",)),
    CallApp("Zoom", "video", ("us.zoom.xos",), ("zoom.us",)),
    CallApp("Webex", "video", ("com.cisco.webexmeetingsapp", "com.webex.meetings"), ("Webex",)),
    CallApp("Slack", "video", ("com.tinyspeck.slackmacgap",), ("Slack",)),
    # Google Meet ships as a Chrome PWA; name it before the browser entry.
    CallApp("Google Meet", "video", ("com.google.Chrome.app.ghbmnnjooekpmoecnnnilnnbdlolhkhi",)),
    # FaceTime plus the macOS call daemons for phone calls (Continuity/iPhone relay).
    CallApp("FaceTime", "phone", _PHONE_IDS, ("FaceTime", "avconferenced", "callservicesd")),
    CallApp("Safari", "video", _SAFARI_IDS, _SAFARI_EXES),
    CallApp("Chrome", "video", ("com.google.Chrome",), ("Google Chrome", "Google Chrome Helper")),
    CallApp("Firefox", "video", ("org.mozilla.firefox",), ("firefox", "Firefox", "Firefox Helper")),
    CallApp("Edge", "video", ("com.microsoft.edgemac",), ("Microsoft Edge", "Microsoft Edge Helper")),
    CallApp("Arc", "video", ("company.thebrowser.Browser",), ("Arc", "Arc Helper")),
    CallApp("Brave", "video", ("com.brave.Browser",), ("Brave Browser", "Brave Browser Helper")),
)


def _bundle_matches(bundle_id: str, candidates: tuple[str, ...]) -> bool:
    return any(bundle_id == c or bundle_id.startswith(c + ".") for c in candidates)


def _executable_matches(name: str, candidates: tuple[str, ...]) -> bool:
    return any(name == c or name.startswith(c + " ") for c in candidates)


def process_name_for_pid(pid: int) -> str:
    """The executable name of ``pid``, or ``""`` (unknown, never a match) when unreadable."""
    try:
        proc = subprocess.run(
            ["ps", "-p", str(pid), "-o", "comm="],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        logger.warning("Could not read the process name of pid %s: %s", pid, exc)
        return ""
    if proc.returncode != 0:
        logger.warning("ps could not name pid %s (status %s)", pid, proc.returncode)
        return ""
    lines = proc.stdout.strip().splitlines()
    return Path(lines[0].strip()).name if lines and lines[0].strip() else ""


def identify_call_apps(
    users: tuple[mic_usage.MicUser, ...] | list[mic_usage.MicUser],
    *,
    name_for_pid: Callable[[int], str] = process_name_for_pid,
) -> list[CallApp]:
    """The listed apps capturing input now, in CALL_APPS order (the "first" wins)."""
    unresolved = [
        user
        for user in users
        if not user.bundle_id or not any(_bundle_matches(user.bundle_id, app.bundle_ids) for app in CALL_APPS)
    ]
    executable_names = [name for name in (name_for_pid(u.pid) for u in unresolved) if name]
    matched: list[CallApp] = []
    for app in CALL_APPS:
        by_bundle = any(_bundle_matches(u.bundle_id, app.bundle_ids) for u in users if u.bundle_id)
        if by_bundle or any(_executable_matches(name, app.executables) for name in executable_names):
            matched.append(app)
    return matched


@dataclass(frozen=True)
class AutostartPrompt:
    prompt_id: str
    app: CallApp


@dataclass(frozen=True)
class AutostartEvent:
    kind: str  # ASKED or CLEARED
    prompt: AutostartPrompt
    outcome: str | None = None  # "expired" for CLEARED; None for ASKED


class NotetakerAutostartMonitor:
    """Time-based debounce and suppression; it never starts anything by itself."""

    def __init__(
        self,
        *,
        debounce_s: float = DEBOUNCE_S,
        clock: Callable[[], float] = time.monotonic,
        prompt_id_factory: Callable[[], str] = lambda: uuid.uuid4().hex,
        name_for_pid: Callable[[int], str] = process_name_for_pid,
    ) -> None:
        self._debounce_s = debounce_s
        self._clock = clock
        self._prompt_id_factory = prompt_id_factory
        self._name_for_pid = name_for_pid
        self._first_seen: dict[str, float] = {}
        self._prompt: AutostartPrompt | None = None
        self._suppressed: set[str] = set()
        self._hold_until_release = False

    @property
    def pending(self) -> AutostartPrompt | None:
        return self._prompt

    def pending_payload(self) -> dict[str, str] | None:
        if self._prompt is None:
            return None
        return {"prompt_id": self._prompt.prompt_id, "app": self._prompt.app.name, "source": self._prompt.app.source}

    def tick(self, *, busy: bool = False) -> list[AutostartEvent]:
        return self.observe(mic_usage.read_mic_users(), busy=busy)

    def observe(self, result: MicUsageResult, *, busy: bool = False) -> list[AutostartEvent]:
        if busy or not isinstance(result, MicUsageOk):
            if not busy:
                logger.warning(
                    "Notetaker autostart: no usable microphone read (%s); no question.",
                    getattr(result, "reason", "unavailable"),
                )
            events = self._clear("expired")
            self._first_seen.clear()
            return events

        apps = identify_call_apps(result.users, name_for_pid=self._name_for_pid)
        names = {app.name for app in apps}
        self._suppressed &= names
        if self._hold_until_release:
            self._suppressed |= names
            self._hold_until_release = False
        self._first_seen = {name: seen for name, seen in self._first_seen.items() if name in names}
        now = self._clock()
        for app in apps:
            self._first_seen.setdefault(app.name, now)

        events = []
        if self._prompt is not None and self._prompt.app.name not in names:
            events.extend(self._clear("expired"))
        if self._prompt is None:
            for app in apps:
                if app.name not in self._suppressed and now - self._first_seen[app.name] >= self._debounce_s:
                    self._prompt = AutostartPrompt(self._prompt_id_factory(), app)
                    events.append(AutostartEvent(ASKED, self._prompt))
                    break
        return events

    def accept(self, prompt_id: str | None) -> AutostartPrompt | None:
        return self._resolve(prompt_id, "accept")

    def decline(self, prompt_id: str | None) -> AutostartPrompt | None:
        return self._resolve(prompt_id, "decline")

    def _resolve(self, prompt_id: str | None, action: str) -> AutostartPrompt | None:
        if self._prompt is None or not prompt_id or prompt_id != self._prompt.prompt_id:
            logger.info("Notetaker autostart: %s refused; not the open prompt.", action)
            return None
        prompt, self._prompt = self._prompt, None
        self._suppressed.add(prompt.app.name)
        return prompt

    def withdraw_pending(self) -> AutostartEvent | None:
        """Expire an open question because a recording starts by hand (ADR-004 point 4)."""
        if self._prompt is None:
            return None
        prompt, self._prompt = self._prompt, None
        self._suppressed.add(prompt.app.name)
        return AutostartEvent(CLEARED, prompt, "expired")

    def hold_until_release(self) -> None:
        """After a recording, suppress every app still using the microphone until it releases."""
        self._hold_until_release = True

    def _clear(self, outcome: str) -> list[AutostartEvent]:
        if self._prompt is None:
            return []
        prompt, self._prompt = self._prompt, None
        return [AutostartEvent(CLEARED, prompt, outcome)]
