"""Exclusive, non-blocking lock on an open file, on POSIX and on Windows.

POSIX uses ``fcntl.flock``; Windows uses ``msvcrt.locking`` on byte 0. Both release the lock when
the handle or descriptor is closed, also when the process dies, so a crash never blocks a later start.
"""

from __future__ import annotations

import os
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import IO


class LockHeldError(OSError):
    """Another handle or process holds the lock."""


def try_lock_exclusive(target: int | IO) -> None:
    """Take an exclusive lock on an open file (descriptor or file object) without waiting.

    Raises ``LockHeldError`` when someone else holds it. Any other OS failure is raised as is,
    so a broken lock call is never mistaken for "someone else holds it".
    """
    fd = target if isinstance(target, int) else target.fileno()
    if sys.platform == "win32":
        import msvcrt

        os.lseek(fd, 0, os.SEEK_SET)
        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            # Windows reports a held region as EACCES (13) or EDEADLOCK (36).
            if exc.errno in (13, 36):
                raise LockHeldError(str(exc)) from exc
            raise
        return
    import fcntl

    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError as exc:
        raise LockHeldError(str(exc)) from exc


def lock_exclusive_wait(target: int | IO, *, timeout: float, interval: float = 0.05) -> None:
    """Take the exclusive lock, retrying until ``timeout`` seconds have passed.

    Raises ``LockHeldError`` (naming the file when known) when it is still held after the wait.
    """
    deadline = time.monotonic() + timeout
    while True:
        try:
            try_lock_exclusive(target)
            return
        except LockHeldError:
            if time.monotonic() >= deadline:
                name = getattr(target, "name", "a data file")
                raise LockHeldError(
                    f"{name} is still locked by another process after {timeout:g}s; retry later"
                ) from None
            time.sleep(interval)


@contextmanager
def sidecar_lock(path: Path, *, timeout: float) -> Iterator[None]:
    """Hold an exclusive lock on ``<name>.lock`` next to ``path``, for appenders and rewriters.

    A rewriter replaces the data file atomically, so a lock on it would sit on an obsolete
    inode. The sidecar is created once and never replaced or deleted; the lock is an OS lock
    released on close, so a killed holder never blocks. Not re-entrant: a second take for the
    same file waits on itself. Raises ``LockHeldError`` when still held after ``timeout``.
    """
    lock_path = path.with_name(path.name + ".lock")
    fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
    with os.fdopen(fd, "r+b") as lock_f:
        lock_exclusive_wait(lock_f, timeout=timeout)
        yield
