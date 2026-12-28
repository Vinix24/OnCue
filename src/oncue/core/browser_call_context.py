"""Optional name for the autostart question when a browser holds the microphone.

The front window title of that browser, read through Automation (AppleScript),
may name the question after a known meeting service. It is a label only. Off by
default (``AUTOSTART_NAME_FROM_BROWSER_TITLE``); every failure gives ``None`` and
never raises into the caller.
"""

from __future__ import annotations

import logging
import re
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

from oncue.core.config import autostart_name_from_browser_title
from oncue.core.paths import resolve_app_resource

logger = logging.getLogger(__name__)

_SERVICES_RELATIVE = Path("config") / "browser_call_services.yaml"
OSASCRIPT_TIMEOUT_S = 2.0
AUTOMATION_DENIED = "-1743"

# Monitor and process names -> the AppleScript application name (Firefox is not scriptable).
_SCRIPTABLE_APPS = {"Chrome": "Google Chrome", "Edge": "Microsoft Edge", "Brave": "Brave Browser"}
_SCRIPTABLE_APPS |= {name: name for name in ("Safari", "Arc", *_SCRIPTABLE_APPS.values())}

_TITLE_OF = {"Safari": "name of front window"}
_denial_logged = False
_patterns: list[tuple[str, list[re.Pattern[str]]]] | None = None


def _load_services(path: Path | None = None) -> list[tuple[str, list[re.Pattern[str]]]]:
    import yaml

    target = path or resolve_app_resource(_SERVICES_RELATIVE)
    data = yaml.safe_load(target.read_text(encoding="utf-8"))
    entries = data.get("services") if isinstance(data, dict) else None
    if not isinstance(entries, list):
        raise ValueError(f"{target}: 'services' must be a list")
    try:
        return [(e["name"].strip(), [re.compile(p, re.IGNORECASE) for p in e["patterns"]]) for e in entries]
    except (KeyError, TypeError, AttributeError) as exc:
        raise ValueError(f"{target}: each service needs a 'name' and a list of 'patterns'") from exc


def service_for_title(title: str | None, services_path: Path | None = None) -> str | None:
    """The meeting-service name a window title contains, or ``None`` (also when the table cannot be read)."""
    global _patterns
    if not isinstance(title, str) or not title.strip():
        return None
    try:
        services = _load_services(services_path) if services_path else _patterns
        if services is None:
            services = _patterns = _load_services()
    except (OSError, ValueError, re.error) as exc:
        logger.warning("Browser call services table unreadable: %s", exc)
        return None
    for name, patterns in services:
        if any(p.search(title) for p in patterns):
            return name
    return None


def read_front_window_title(browser: str) -> str | None:
    """The title of ``browser``'s front window, or ``None`` on any error. Logs a denial once per run."""
    global _denial_logged
    app = _SCRIPTABLE_APPS.get(browser)
    if app is None or sys.platform != "darwin":
        return None
    try:
        target = _TITLE_OF.get(app, "title of active tab of front window")
        script = f'tell application "{app}" to get {target}'
        proc = subprocess.run(
            ["osascript", "-e", script],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=OSASCRIPT_TIMEOUT_S,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        logger.info("Could not read the %s window title: %s", app, exc)
        return None
    if proc.returncode != 0:
        if AUTOMATION_DENIED in (proc.stderr or "") and not _denial_logged:
            _denial_logged = True
            logger.warning("Automation permission for %s was denied; no name from the title.", app)
        return None
    title = (proc.stdout or "").strip()
    return title or None


def name_for_browser(
    browser: str,
    *,
    enabled: Callable[[], bool] = autostart_name_from_browser_title,
    reader: Callable[[str], str | None] = read_front_window_title,
) -> str | None:
    """A meeting-service name for the question about ``browser``, or ``None`` to keep the browser's name."""
    try:
        if browser not in _SCRIPTABLE_APPS or not enabled():
            return None
        return service_for_title(reader(browser))
    except Exception:  # vnx-silent-except: a label is optional and must never stop the prompt
        logger.warning("Naming the question from the browser title failed.", exc_info=True)
        return None
