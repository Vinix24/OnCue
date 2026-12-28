#!/usr/bin/env python3
"""Take the README pictures of the library: docs/assets/library.png and library-nl.png.

The script copies the tracked app code into a temporary folder, fills that copy with invented
recordings, starts the one OnCue server there on a free port with a temporary HOME, and takes
the pictures with Playwright in the installed Google Chrome. It never reads this checkout's
``data/`` folder, your OnCue data folder or a running OnCue.

Run it with a Python that has Playwright, and name the Python that has OnCue's dependencies:

    python3 scripts/library_screenshots.py --server-python .venv/bin/python
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
APP_PATHS = ("src", "dashboard", "config", "pyproject.toml")

FOLDERS = {"en": ("Project Atlas", "Team"), "nl": ("Project Atlas", "Team")}
# (days ago, hour, minute, minutes long, type, folder index or None, English title, Dutch title)
RECORDINGS = (
    (0, 9, 30, 24, "meeting", 1, "Weekly team meeting", "Wekelijks teamoverleg"),
    (1, 14, 0, 38, "meeting", 0, "Intake call", "Intakegesprek"),
    (2, 11, 15, 52, "meeting", 0, "Design review", "Ontwerpbespreking"),
    (3, 16, 45, 6, "self", None, "Notes after the workshop", "Notities na de workshop"),
    (6, 10, 0, 67, "meeting", 1, "Quarterly planning", "Kwartaalplanning"),
    (8, 13, 30, 17, "call", None, "Follow-up call", "Opvolggesprek"),
    (10, 15, 0, 41, "meeting", 0, "Onboarding session", "Kennismakingssessie"),
    (13, 9, 0, 29, "meeting", 1, "Retrospective", "Terugblik"),
)
LINES = {
    "en": ("Me", "Other", "Shall we start with the open points?", "Yes, the planning is the first one."),
    "nl": ("Ik", "Gesprekspartner", "Zullen we met de open punten beginnen?", "Ja, eerst de planning."),
}
SUMMARIES = {
    "en": "The open points and the planning were discussed.",
    "nl": "De open punten en de planning zijn besproken.",
}


def copy_app(target: Path) -> None:
    listed = subprocess.run(
        ["git", "ls-files", "-z", "--", *APP_PATHS], cwd=ROOT, check=True, capture_output=True, text=True
    ).stdout
    for name in filter(None, listed.split("\0")):
        destination = target / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / name, destination)


def write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def seed_recording(app: Path, lang: str, today: dt.date, spec: tuple) -> str:
    days, hour, minute, length, kind, _folder, title_en, title_nl = spec
    started = dt.datetime.combine(today - dt.timedelta(days=days), dt.time(hour, minute))
    session_id = f"{started:%Y%m%d-%H%M%S}-aaaaaa"
    session = app / "data" / "sessions" / session_id
    me, other, question, answer = LINES[lang]
    title = title_en if lang == "en" else title_nl
    metadata = {
        "title": title,
        "duration_ms": length * 60_000,
        "stream_labels": ["self"] if kind == "self" else ["self", "prospect"],
    }
    if kind == "call":
        metadata["prospect_source"] = "audiotee_call"
    write_json(session / "metadata.json", metadata)
    (session / "transcript.md").write_text(f"[00:04] {me}: {question}\n[00:09] {other}: {answer}\n", encoding="utf-8")
    write_json(
        app / "data" / "reports" / f"{started:%Y-%m-%dT%H-%M-%S}_{session_id}_report.json",
        {"session_id": session_id, "short_summary": SUMMARIES[lang], "call_duration_ms": length * 60_000},
    )
    return session_id


def seed(app: Path, lang: str) -> None:
    """Recordings, folders and a finished first start, in the formats the app itself writes."""
    today = dt.date.today()
    folders = {uuid.uuid4().hex: name for name in FOLDERS[lang]}
    ids = list(folders)
    assignments = {}
    for spec in RECORDINGS:
        session_id = seed_recording(app, lang, today, spec)
        if spec[5] is not None:
            assignments[session_id] = ids[spec[5]]
    write_json(app / "data" / "sessions" / ".folders.json",
               {"version": 1, "folders": folders, "assignments": assignments})
    stamp = dt.datetime.now(dt.UTC).isoformat()
    write_json(app / "data" / "first_start.json",
               {"privacy_version": 1, "privacy_accepted_at": stamp, "completed_at": stamp})


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def wait_for(url: str, server: subprocess.Popen, timeout_s: float = 60.0) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if server.poll() is not None:
            raise RuntimeError(f"the server stopped with exit code {server.returncode}")
        try:
            with urllib.request.urlopen(url, timeout=2):
                return
        except OSError:
            time.sleep(0.3)
    raise RuntimeError(f"the server did not answer on {url}")


def shoot(url: str, output: Path, lang: str, executable: str | None) -> None:
    from playwright.sync_api import sync_playwright

    launch = {"executable_path": executable} if executable else {"channel": "chrome"}
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(**launch)
        try:
            page = browser.new_page(viewport={"width": 960, "height": 680}, device_scale_factor=2,
                                    color_scheme="light", locale=lang)
            page.goto(url)
            page.locator("#list tr").nth(len(RECORDINGS) - 1).wait_for()
            page.wait_for_selector("#rec:not(.disabled)")
            page.wait_for_timeout(1000)
            page.screenshot(path=str(output))
        finally:
            browser.close()


def capture(lang: str, server_python: str, output: Path, executable: str | None) -> None:
    with tempfile.TemporaryDirectory(prefix="oncue-shots-") as folder:
        app, home = Path(folder) / "app", Path(folder) / "home"
        home.mkdir()
        copy_app(app)
        seed(app, lang)
        port = free_port()
        # A clean environment: no keys, settings or folders of the person running this.
        env = {"PATH": os.environ.get("PATH", ""), "HOME": str(home), "TMPDIR": folder,
               "PYTHONPATH": str(app / "src"), "LANGUAGE": lang, "WS_HUB_PORT": str(port),
               "NOTETAKER_AUTOSTART": "false", "AUTOSTART_MONITOR_ENABLED": "false",
               # A source checkout has every Pro feature on; the picture must show the free app.
               "ONCUE_DEV_TIER": "free"}
        server = subprocess.Popen([server_python, "-m", "oncue.server", "--port", str(port)], cwd=app, env=env)
        try:
            url = f"http://127.0.0.1:{port}/"
            wait_for(url, server)
            shoot(url, output, lang, executable)
        finally:
            server.terminate()
            server.wait(timeout=30)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--server-python", default=sys.executable, help="Python with OnCue's dependencies")
    parser.add_argument("--browser", help="Chromium executable; default is the installed Google Chrome")
    parser.add_argument("--output", type=Path, default=ROOT / "docs" / "assets")
    args = parser.parse_args()
    server_python = os.path.abspath(args.server_python)  # not resolve(): a venv python is a symlink
    for lang, name in (("en", "library.png"), ("nl", "library-nl.png")):
        capture(lang, server_python, args.output.resolve() / name, args.browser)
        print(f"Saved {args.output / name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
