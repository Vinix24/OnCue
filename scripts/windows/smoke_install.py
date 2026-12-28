#!/usr/bin/env python3
"""Install the built Windows installer, start OnCue, check /api/status, uninstall (ADR-012, WI-4)."""

import argparse
import json
import os
import re
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

STATES = {"idle", "waiting_for_config", "call_active"}
MARKER = "user-file-kept.txt"
_PORT = re.compile(r"^\s*(?:export\s+)?WS_HUB_PORT\s*=\s*['\"]?(\d+)['\"]?\s*(?:#.*)?$")


def install_args(installer, install_dir, log):
    return [str(installer), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/CURRENTUSER",
            f"/DIR={install_dir}", f"/LOG={log}"]


def uninstall_args(install_dir):
    return [str(Path(install_dir) / "unins000.exe"), "/VERYSILENT", "/SUPPRESSMSGBOXES"]


def launcher_args(install_dir):  # the Start-menu shortcut command from packaging/windows/oncue.iss
    return [str(Path(install_dir) / "pythonw.exe"), "-B", str(Path(install_dir) / "oncue_launcher.pyw")]


def read_port(user_data, environ):
    """Like WebSocketConfig.from_env after load_env: process env, then user-data .env, then 8760."""
    env_file, value = Path(user_data) / ".env", environ.get("WS_HUB_PORT")
    if value is None and env_file.is_file():
        found = [m.group(1) for m in map(_PORT.match, env_file.read_text(encoding="utf-8").splitlines()) if m]
        value = found[-1] if found else None
    return int(value or 0) or 8760


def fetch_status(port):
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/status", timeout=3) as response:
        return response.status, response.read().decode("utf-8", "replace")


def check_status(code, body):
    """None for HTTP 200 with the expected JSON shape, else why not."""
    try:
        data = json.loads(body)
    except ValueError:
        data = None
    if code == 200 and isinstance(data, dict) and set(data) == {"state"} and data["state"] in STATES:
        return None
    return f"HTTP {code}, unexpected shape: {body[:80]!r}"


def poll_status(fetch, timeout, alive=lambda: True, sleep=time.sleep, clock=time.monotonic):
    """None once the status is right, else the last problem seen."""
    deadline, problem = clock() + timeout, None
    while alive():
        try:
            problem = check_status(*fetch())
        except OSError as exc:  # URLError and refused connections are OSErrors
            problem = f"no answer: {exc}"
        if problem is None:
            return None
        if clock() >= deadline:
            return f"{problem} (after {timeout}s)"
        sleep(1.0)
    return "the app exited before /api/status answered"


def check_uninstalled(install_dir, owned, user_data, wait=10.0):
    install_dir, deadline = Path(install_dir), time.monotonic() + wait
    while (left := sorted(str(r) for r in owned if (install_dir / r).exists())) and time.monotonic() < deadline:
        time.sleep(0.5)  # Inno removes unins000.exe through a helper copy just after the call returns
    problems = [f"installer-owned files remain: {left[:5]}"] if left else []
    if not (install_dir / MARKER).is_file():
        problems.append(f"user file {MARKER} was removed from the install folder")
    if not Path(user_data).is_dir():
        problems.append(f"user-data directory {user_data} was removed")
    return problems


def stop(process):
    if process.poll() is None:
        kill = ["taskkill", "/F", "/T", "/PID", str(process.pid)] if os.name == "nt" else ["kill", str(process.pid)]
        subprocess.run(kill, capture_output=True, check=False)
        process.wait(timeout=30)


def run_smoke(installer, work, timeout):
    app, user_root = work / "app", work / "local"
    user_data, process, failures = user_root / "OnCue", None, []
    env = {**os.environ, "LOCALAPPDATA": str(user_root), "ONCUE_SKIP_MODEL_DOWNLOAD": "1"}
    try:
        code = subprocess.run(install_args(installer, app, work / "install.log"), timeout=300, check=False).returncode
        if code != 0 or not (app / "oncue_launcher.pyw").is_file():
            return [f"install: exit {code} or oncue_launcher.pyw missing"]
        owned = {p.relative_to(app) for p in app.rglob("*") if p.is_file()}
        (app / MARKER).write_text("kept\n", encoding="utf-8")
        with (work / "launcher.out").open("w") as out:  # pythonw has no console: keep import errors visible
            process = subprocess.Popen(launcher_args(app), cwd=app, env=env, stdout=out, stderr=out)
        failures += [f"start: {p}" for p in [poll_status(lambda: fetch_status(read_port(user_data, env)), timeout,
                                                        alive=lambda: process.poll() is None)] if p]
        stop(process)
        code = subprocess.run(uninstall_args(app), timeout=300, check=False).returncode
        failures += [f"uninstall: unins000.exe exit {code}"] if code else []
        failures += [f"uninstall: {p}" for p in check_uninstalled(app, owned, user_data)]
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        failures.append(f"smoke: {type(exc).__name__}: {exc}")
    finally:
        if process is not None:
            stop(process)
        if failures:
            for log in (user_data / "data/logs/windows-launcher.log", work / "launcher.out"):
                lines = log.read_text(errors="replace").splitlines()[-40:] if log.is_file() else ["(missing)"]
                print(f"--- {log.name} tail ---\n" + "\n".join(lines))
    return failures


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("--installer", "--work-dir"):
        parser.add_argument(name, type=Path, required=True)
    parser.add_argument("--timeout", type=float, default=120.0)
    args = parser.parse_args(argv)
    args.work_dir.mkdir(parents=True, exist_ok=True)
    failures = run_smoke(args.installer, args.work_dir, args.timeout)
    print("\n".join(f"FAIL {line}" for line in failures) if failures else "OK install, start, /api/status, uninstall")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
