#!/usr/bin/env python3
"""Serialize full test runs across processes on one machine.

Usage: ``python scripts/with_full_test_lock.py -- <command> [args...]``

Takes an exclusive ``flock`` on ``$ONCUE_FULL_TEST_LOCK`` (default
``$HOME/.cache/oncue/full-test.lock``), then ``execvp``s the command with the
locked fd made inheritable, so the test process itself holds the lock until it
exits or is killed and the kernel releases it. A second run waits, with no
timeout, until the first one is done. Exit code is the command's own (127 when
it cannot be executed).

Only ``scripts/ci.sh`` (Gate 2) and the ``ci.yml`` pytest step go through this
wrapper; a plain ``python -m pytest tests/`` does not take the lock. To run a
full suite by hand under the lock, use::

    python scripts/with_full_test_lock.py -- python -m pytest tests/ -q -n 2 --dist loadgroup
"""

from __future__ import annotations

import errno
import fcntl
import json
import os
import sys
import time
from datetime import datetime

DEFAULT_LOCK_RELATIVE = (".cache", "oncue", "full-test.lock")
POLL_SECONDS = 0.2
REPORT_SECONDS = 60.0


def lock_path() -> str:
    """Return the configured lock file, or the per-user default under $HOME."""
    configured = os.environ.get("ONCUE_FULL_TEST_LOCK")
    if configured:
        return configured
    return os.path.join(os.path.expanduser("~"), *DEFAULT_LOCK_RELATIVE)


def _try_lock(fd: int) -> bool:
    """Take the exclusive lock without blocking.

    Returns True when acquired, False only for the documented contention errors.
    Any other OSError (EBADF, ENOLCK, ...) propagates: a lock we cannot verify
    must not silently turn into an unlocked run.
    """
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        if exc.errno in (errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK):
            return False
        raise
    return True


def _read_holder(fd: int) -> dict | None:
    """Read the holder record for display only.

    A missing or garbled record never means the lock is free; the flock result
    decides that. The record only lets a waiter name the holder.
    """
    try:
        os.lseek(fd, 0, os.SEEK_SET)
        raw = os.read(fd, 4096)
    except OSError:
        return None
    if not raw.strip():
        return None
    try:
        info = json.loads(raw.decode("utf-8", errors="replace"))
    except json.JSONDecodeError:
        return None
    return info if isinstance(info, dict) else None


def _describe_holder(fd: int, path: str) -> str:
    info = _read_holder(fd)
    if not info:
        return f"{path} (holder not recorded yet)"
    return f"{path} (held by pid {info.get('pid')}, cwd {info.get('cwd')}, started {info.get('started')})"


def _publish_holder(fd: int, path: str) -> None:
    """Record pid, cwd and start time so a later waiter can name this holder."""
    info = {
        "pid": os.getpid(),
        "cwd": os.getcwd(),
        "started": datetime.now().astimezone().isoformat(timespec="seconds"),
        "lock": path,
    }
    payload = (json.dumps(info, ensure_ascii=False) + "\n").encode("utf-8")
    os.ftruncate(fd, 0)
    os.lseek(fd, 0, os.SEEK_SET)
    while payload:
        written = os.write(fd, payload)
        if written <= 0:
            raise OSError(errno.EIO, "short write while recording the lock holder")
        payload = payload[written:]


def main(argv: list[str]) -> int:
    command = argv[1:] if argv[:1] == ["--"] else argv
    if not command:
        print("usage: with_full_test_lock.py -- <command> [args...]", file=sys.stderr)
        return 2

    path = lock_path()
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)

    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    started_waiting = time.monotonic()
    last_report = started_waiting
    first_attempt = True
    while not _try_lock(fd):
        now = time.monotonic()
        if first_attempt:
            print(
                f"with_full_test_lock: waiting for {_describe_holder(fd, path)}",
                file=sys.stderr,
                flush=True,
            )
            first_attempt = False
            last_report = now
        elif now - last_report >= REPORT_SECONDS:
            print(
                f"with_full_test_lock: still waiting after {now - started_waiting:.0f}s "
                f"for {_describe_holder(fd, path)}",
                file=sys.stderr,
                flush=True,
            )
            last_report = now
        time.sleep(POLL_SECONDS)

    _publish_holder(fd, path)
    # The exec'd command must inherit the locked fd; that keeps the lock alive
    # for the whole test run and lets the kernel release it on exit or kill.
    os.set_inheritable(fd, True)
    try:
        os.execvp(command[0], command)
    except OSError as exc:
        print(f"with_full_test_lock: cannot exec {command[0]!r}: {exc}", file=sys.stderr)
        return 127
    return 0  # pragma: no cover - execvp does not return on success


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
