"""The one startup check for an older OnCue (plan 3.3 point 3).

Removed in the first minor release after the release that ships the one server.

Read-only: it reads the old ``data/run/notetaker.json`` and ``copilot.json``, writes no file, has
no timer and adds nothing to ``/status``. A dead pid is ignored; a live pid whose port answers,
and which is not this process, stops the start with a message that says how to stop it.
"""

from __future__ import annotations

import json
import os
import socket
from pathlib import Path

from oncue.core.paths import resolve_app_support

OLD_RUN_FILES = ("notetaker.json", "copilot.json")
CONNECT_TIMEOUT_S = 0.3


class OldInstanceRunningError(RuntimeError):
    """An older OnCue is still running; the message names it and how to stop it."""


def _read_run_file(path: Path) -> dict[str, int] | None:
    """The ``{"pid", "port"}`` pair, or ``None`` when the file is absent or not a valid pair."""
    try:
        payload = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    pid, port = payload.get("pid"), payload.get("port")
    for value in (pid, port):
        if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
            return None
    return {"pid": pid, "port": port}


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _port_answers(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=CONNECT_TIMEOUT_S):
            return True
    except OSError:
        return False


def refuse_if_old_instance_runs(data_dir: Path | None = None) -> None:
    """Raise ``OldInstanceRunningError`` for a live old instance whose port answers; otherwise return."""
    base = Path(data_dir) if data_dir is not None else resolve_app_support() / "data"
    for name in OLD_RUN_FILES:
        content = _read_run_file(base / "run" / name)
        if content is None or content["pid"] == os.getpid() or not _pid_alive(content["pid"]):
            continue
        if _port_answers(content["port"]):
            raise OldInstanceRunningError(
                f"An older OnCue is still running (process {content['pid']}, port {content['port']}). "
                f"Quit it first, for example with 'kill {content['pid']}', then start OnCue again."
            )
