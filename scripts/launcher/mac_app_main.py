#!/usr/bin/env python3
"""Frozen engine of OnCue.app (py2app), started only by the native shell.

The shell owns the windows and recording bar. With ONCUE_SHELL=1 this process
starts the one server, prepares the speech model and speed check, and announces
its endpoint to the shell. Direct execution refuses without starting anything.
"""

from __future__ import annotations

import json
import os
import signal
import socket
import sys
import threading
import time
import urllib.request
from pathlib import Path


def probe_port(port: int, timeout: float = 1.0) -> dict | str | None:
    """None when 127.0.0.1:port is free, the ``/status`` JSON when an OnCue answers, else ``"other"``."""
    try:
        socket.create_connection(("127.0.0.1", port), timeout=timeout).close()
    except OSError:
        return None
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/status", timeout=timeout) as resp:
            body = json.loads(resp.read().decode("utf-8"))
    except (OSError, ValueError):
        return "other"
    # The notetaker's /status carries these keys; a foreign service on the port does not.
    if isinstance(body, dict) and "phase" in body and "pid" in body:
        return body
    return "other"


def _default_port() -> int:
    """The one server's port: ``WS_HUB_PORT`` from the environment or ``.env``, 8760 by default."""
    from oncue.core.config import WebSocketConfig, load_env

    load_env()
    return WebSocketConfig.from_env().port


#: Set by the macOS shell that starts this process as its engine: no browser, no bar, no speed dialog.
SHELL_ENV = "ONCUE_SHELL"
#: The runtime's stdout line when the server refuses to start (an older OnCue runs, or a second one server).
START_REFUSED_PREFIX = "ONCUE_START_REFUSED: "
#: The runtime's stdout line when its port is taken by another program; the shell shows that state.
PORT_TAKEN_PREFIX = "ONCUE_PORT_TAKEN port="


def shell_port(environ: dict[str, str], default_port) -> int:
    """``ONCUE_SERVER_PORT`` when the user pinned one, else the one server's configured port."""
    pinned = environ.get("ONCUE_SERVER_PORT", "").strip()
    if not pinned:
        return int(default_port())
    if not pinned.isdigit() or not 0 < int(pinned) < 65536:
        raise SystemExit(f"ONCUE_SERVER_PORT must be a TCP port, got {pinned!r}")
    return int(pinned)


def announce_when_ready(port: int, root: Path | None = None, timeout: float = 60.0, out=None) -> bool:
    """Once this process answers ``/status`` as OnCue: endpoint file, then the ready line on stdout (the shell's pipe).

    stdout then points at stderr, so a shell that exits early never turns a later print into a broken pipe.
    """
    from oncue.core import server_endpoint

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/status", timeout=1) as resp:
                body = json.loads(resp.read().decode("utf-8"))
        except (OSError, ValueError):
            time.sleep(0.25)
            continue
        if server_endpoint.is_oncue_status(body) and body["pid"] == os.getpid():
            server_endpoint.write_endpoint(port, root)
            stream = sys.stdout if out is None else out
            try:
                print(server_endpoint.ready_line(port), file=stream, flush=True)
            except BrokenPipeError:
                print("OnCue shell closed the ready pipe before the ready line was written", file=sys.stderr)
                return False
            finally:
                if out is None:
                    os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
            return True
        time.sleep(0.25)
    print(f"OnCue did not answer /status on port {port} within {timeout:.0f} s", file=sys.stderr)
    return False


def run_for_shell(environ: dict[str, str] | None = None) -> int:
    """The engine of the macOS shell: the one server without the bar, announced through the endpoint file."""
    from oncue.core import server_endpoint
    from oncue.core.model_download import ModelDownloader
    from oncue.core.paths import ensure_app_support_tree, seed_app_support_defaults

    env = os.environ if environ is None else environ
    ensure_app_support_tree()
    seed_app_support_defaults()
    port = shell_port(env, _default_port)
    if probe_port(port) is not None:
        print(f"{PORT_TAKEN_PREFIX}{port}", flush=True)
        return 1
    downloader = ModelDownloader()
    downloader.ensure()
    from oncue.core.app_speed_check import start_after_download
    from oncue.server.main import StartRefusedError, serve

    start_after_download(downloader)
    threading.Thread(target=announce_when_ready, args=(port,), daemon=True).start()

    def on_sigterm(signum, _frame):
        raise SystemExit(128 + signum)

    # uvicorn re-raises SIGTERM after its graceful shutdown; this handler turns that into an exit that runs `finally`.
    signal.signal(signal.SIGTERM, on_sigterm)
    try:
        return serve(["--port", str(port)], model_downloader=downloader)  # the shell owns the bar
    except StartRefusedError as exc:
        print(f"{START_REFUSED_PREFIX}{exc}", flush=True)
        return 1
    finally:
        server_endpoint.remove_endpoint()


def main() -> int:
    if os.environ.get(SHELL_ENV) == "1":
        return run_for_shell()
    print("Start OnCue from OnCue.app.", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
