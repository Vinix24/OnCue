"""One new server per computer: an exclusive file lock on ``data/run/one-server.lock``, held for the process lifetime.

The lock is ``fcntl.flock`` on POSIX and ``msvcrt.locking`` on Windows (see ``oncue.core.file_lock``).
"""

from __future__ import annotations

from pathlib import Path
from typing import IO

from oncue.core.file_lock import try_lock_exclusive
from oncue.core.paths import resolve_app_support

LOCK_NAME = "one-server.lock"


class AnotherServerRunningError(RuntimeError):
    """A second OnCue server was started."""


def take_instance_lock(data_dir: Path | None = None) -> IO[str]:
    """Take the lock or raise ``AnotherServerRunningError``. Keep the returned handle open until exit."""
    base = Path(data_dir) if data_dir is not None else resolve_app_support() / "data"
    path = base / "run" / LOCK_NAME
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = open(path, "a+")  # noqa: SIM115 - held for the process lifetime
    try:
        try_lock_exclusive(handle)
    except OSError as exc:
        handle.close()
        raise AnotherServerRunningError(
            "OnCue is already running on this computer. Open the running one instead."
        ) from exc
    return handle
