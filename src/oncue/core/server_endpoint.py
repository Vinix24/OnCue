"""``run/server.json``, the file the macOS shell reads to find the running OnCue server.

The shell trusts it only with a ``/status`` that has the identity below and the same pid (app-schil.md 2.6).
"""

from __future__ import annotations

import contextlib
import json
import os
import tempfile
import time
from pathlib import Path

from oncue import __version__
from oncue.core.paths import resolve_app_support

SCHEMA = 1
APP_NAME = "oncue"
READY_PREFIX = "ONCUE_READY port="


def endpoint_file(root: Path | None = None) -> Path:
    return (Path(root) if root is not None else resolve_app_support()) / "run" / "server.json"


def write_endpoint(port: int, root: Path | None = None) -> Path:
    """Write ``{schema, port, pid, started_at, version}`` atomically: temp file, then replace."""
    if not isinstance(port, int) or isinstance(port, bool) or not 0 < port < 65536:
        raise ValueError(f"not a TCP port: {port!r}")
    path = endpoint_file(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"schema": SCHEMA, "port": port, "pid": os.getpid(), "started_at": time.time(), "version": __version__}
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=".server.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as handle:
            json.dump(payload, handle, allow_nan=False)
        os.replace(tmp_name, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp_name)
        raise
    return path


def read_endpoint(root: Path | None = None) -> dict | None:
    """The file content, or ``None`` when it is absent, unreadable or not this schema."""
    try:
        payload = json.loads(endpoint_file(root).read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(payload, dict) or payload.get("schema") != SCHEMA:
        return None
    port, pid = payload.get("port"), payload.get("pid")
    if not _is_int(port) or not 0 < port < 65536 or not _is_int(pid) or pid <= 1:
        return None
    return payload


def remove_endpoint(root: Path | None = None) -> bool:
    """Remove the file only when this process wrote it."""
    content = read_endpoint(root)
    if content is None or content["pid"] != os.getpid():
        return False
    with contextlib.suppress(FileNotFoundError):
        endpoint_file(root).unlink()
    return True


def is_oncue_status(body: object) -> bool:
    """True only for a ``/status`` body with ``app == "oncue"``, a string ``phase`` and an integer ``pid``."""
    return (
        isinstance(body, dict)
        and body.get("app") == APP_NAME
        and isinstance(body.get("phase"), str)
        and _is_int(body.get("pid"))
    )


def ready_line(port: int) -> str:
    return f"{READY_PREFIX}{port}"


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)
