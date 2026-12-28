"""First-start speed check of the .dmg app.

The wizard and bootstrap.sh run the check for the other installs; the app has neither. It runs
once, in the background, after the model download is done, and stores the outcome in a small state
file so later starts skip it. The app only runs its bundled model, so here the check decides
between live and "too slow, notetaker afterwards" and never switches the model.
"""

from __future__ import annotations

import json
import logging
import os
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from oncue.core.file_lock import LockHeldError, try_lock_exclusive
from oncue.core.paths import resolve_app_path

logger = logging.getLogger(__name__)

STATE_RELATIVE = "data/state/speed_check.json"
STATE_VERSION = 1
# A check that fails (no binary, no text) is retried on the next starts, but not forever.
MAX_ATTEMPTS = 3
STATUS_DONE, STATUS_FAILED = "done", "failed"
RESULT_SKIPPED, RESULT_DONE, RESULT_FAILED, RESULT_MISSING_CLIPS = "skipped", "done", "failed", "missing_clips"
POLL_SECONDS = 2.0


def state_path() -> Path:
    return resolve_app_path(STATE_RELATIVE)


def read_state(path: Path | None = None) -> dict[str, Any] | None:
    """The stored outcome, or None when there is none. An unreadable file counts as none: the check runs again."""
    target = path or state_path()
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("version") != STATE_VERSION:
        return None
    return data


def _attempt_count(state: dict[str, Any] | None) -> int:
    """How many measuring attempts are stored; anything but a real integer counts as none."""
    attempts = state.get("attempts") if state else 0
    return attempts if isinstance(attempts, int) and not isinstance(attempts, bool) else 0


def should_run(state: dict[str, Any] | None) -> bool:
    if state is None:
        return True
    if state.get("status") == STATUS_DONE:
        return False
    return _attempt_count(state) < MAX_ATTEMPTS


def write_state(state: dict[str, Any], path: Path | None = None) -> None:
    """Write via a temporary file and ``os.replace``: a crash never leaves half a state file."""
    target = path or state_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".tmp")
    tmp.write_text(json.dumps({"version": STATE_VERSION, **state}, sort_keys=True), encoding="utf-8")
    os.replace(tmp, target)


def run_once(path: Path | None = None, env_path: str | Path | None = None, runner: Callable | None = None) -> str:
    """Run the check unless it is stored as done.

    Returns ``skipped``, ``done``, ``failed`` or ``missing_clips``. A missing clip is a broken
    build, not a slow computer: it is logged once and leaves the stored state alone, so it does
    not use up one of the ``MAX_ATTEMPTS`` a measuring failure is allowed.
    """
    previous = read_state(path)
    if not should_run(previous):
        return RESULT_SKIPPED
    from oncue.core import setup_speed

    attempts = _attempt_count(previous)
    try:
        choice, measurement, message = (runner or setup_speed.run_speed_check)(env_path, can_switch_model=False)
    except setup_speed.MissingSpeedCheckClipsError as exc:
        logger.warning("The speed check cannot run: %s", exc)
        return RESULT_MISSING_CLIPS
    except Exception as exc:  # a background thread must not take the app down; the failure is stored and logged
        logger.exception("The first-start speed check failed")
        write_state({"status": STATUS_FAILED, "attempts": attempts + 1, "detail": str(exc)}, path)
        return RESULT_FAILED
    write_state(
        {
            "status": STATUS_DONE,
            "attempts": attempts + 1,
            "tier": choice.tier,
            "live_ok": choice.live_ok,
            "rtf": round(measurement.rtf, 3),
            "message": message,
        },
        path,
    )
    return RESULT_DONE


def _claim_lock(path: Path | None) -> int | None:
    """Take the check's lock, or None when another launch is measuring right now.

    Record and Live coach can run at the same time, in two processes. Both would otherwise
    measure the moment the model becomes ready. The lock is released by closing the file
    descriptor, also when the process dies, so a crashed check never blocks a later start.
    """
    state = path or state_path()
    target = state.with_name(state.name + ".lock")
    target.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(target, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        try_lock_exclusive(fd)
    except LockHeldError:
        os.close(fd)
        return None
    return fd


def start_after_download(
    downloader: Any,
    path: Path | None = None,
    env_path: str | Path | None = None,
    runner: Callable | None = None,
    stop: threading.Event | None = None,
    poll_seconds: float = POLL_SECONDS,
) -> threading.Thread | None:
    """Run the check in a daemon thread once the model is ready; None when it is stored as done.

    The first screen never waits for it. A failed download keeps the thread polling: the start page
    offers a retry, and the check has nothing to measure until the model is there. Only one launch
    measures: the thread that holds ``_claim_lock`` runs it, the other (the second start mode) stops.
    """
    previous = read_state(path)
    if not should_run(previous):
        return None
    baseline = _attempt_count(previous)
    halt = stop or threading.Event()

    def _wait_and_run() -> None:
        while not halt.is_set():
            if downloader.status().get("state") == "ready":
                fd = _claim_lock(path)
                if fd is None:
                    return  # the other start mode is measuring right now
                try:
                    if _attempt_count(read_state(path)) != baseline:
                        return  # the other start mode measured while we waited
                    run_once(path, env_path, runner)
                finally:
                    os.close(fd)
                return
            halt.wait(poll_seconds)

    thread = threading.Thread(target=_wait_and_run, daemon=True, name="first-start-speed-check")
    thread.start()
    return thread
