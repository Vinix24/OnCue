"""``python -m oncue.server``: serve the notetaker and Live coach on one port."""

from __future__ import annotations

import argparse
import sys
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from oncue.core.config import WebSocketConfig, load_env
from oncue.core.logging import configure_logging

LOCAL_HOSTS = {"localhost", "127.0.0.1"}


class StartRefusedError(RuntimeError):
    """The start was refused (an older OnCue runs, or a second one server); the message tells the user why."""


def serve(
    argv: list[str] | None = None,
    *,
    open_browser: Callable[[int], Any] | None = None,
    bar_executable: Path | None = None,
    model_downloader: Any = None,
) -> int:
    """Run the one server until SIGTERM, with the recording bar when ``bar_executable`` is given.

    Raises ``StartRefusedError`` when the start is refused (an older OnCue runs, or a second one server).

    ``open_browser`` gets the port once, off-thread, unless ``--login`` (the login item's argument) was passed.
    """
    import uvicorn

    from oncue.server.app import create_app
    from oncue.server.instance_lock import AnotherServerRunningError, take_instance_lock
    from oncue.server.legacy_guard import OldInstanceRunningError, refuse_if_old_instance_runs
    from oncue.server.lifecycle import BarSupervisor

    load_env()
    defaults = WebSocketConfig.from_env()
    parser = argparse.ArgumentParser(prog="python -m oncue.server")
    parser.add_argument("--host", default=defaults.host)
    parser.add_argument("--port", type=int, default=defaults.port)
    parser.add_argument("--login", action="store_true", help="started at login: open no browser")
    args = parser.parse_args(argv)
    if args.host not in LOCAL_HOSTS:
        raise ValueError("The local server must bind to localhost")
    # Before the app exists: uvicorn runs the lifespan (recovery) before it binds, so a refused start must not reach it.
    try:
        instance_lock = take_instance_lock()
        refuse_if_old_instance_runs()
    except (AnotherServerRunningError, OldInstanceRunningError) as exc:
        raise StartRefusedError(str(exc)) from exc
    log_path = configure_logging(file_name="recorder.log")
    from oncue.core.ai_services_sync import start_once

    start_once()
    print(f"Log: {log_path}")
    print(f"OnCue: http://{args.host}:{args.port}")
    # uvicorn handles SIGTERM and runs the lifespan shutdown, which finishes a running recording.
    bar = BarSupervisor(bar_executable, args.port) if bar_executable is not None else None
    app = create_app(port=args.port, bar=bar, model_downloader=model_downloader)
    if open_browser is not None and not args.login:
        threading.Thread(target=open_browser, args=(args.port,), daemon=True, name="front-door-open").start()
    try:
        uvicorn.run(app, host=args.host, port=args.port, log_level="warning")
    finally:
        instance_lock.close()
    return 0


def serve_or_report(argv: list[str] | None = None, **kwargs: Any) -> int:
    """``serve`` for the command line: a refused start is one stderr line and exit code 1."""
    try:
        return serve(argv, **kwargs)
    except StartRefusedError as exc:
        print(f"OnCue did not start: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(serve_or_report())
