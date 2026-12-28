"""Settings window rules: Recording tab validation (written via the wizard's ``.env`` writer) and What's new."""

from __future__ import annotations

import os
import threading
from collections.abc import Collection, Mapping
from pathlib import Path

from oncue.core import calendar_ics_fetch, i18n
from oncue.core.env_writer import read_env_value, set_env_var, set_env_vars

# Saves run in request threads: .env and os.environ must change together, or keep_audio() reads a stale value.
_apply_lock = threading.Lock()

# Page key -> .env key. A key that is not in this table is refused.
RECORDING_KEYS = {
    "mic": "MIC_INPUT_DEVICE",
    "keep_audio": "NOTETAKER_KEEP_AUDIO",
    "autostart": "NOTETAKER_AUTOSTART",
    "calendar_context": "CALENDAR_CONTEXT_ENABLED",
    "calendar_ics_url": "CALENDAR_ICS_URL",
}


class SettingsError(ValueError):
    """Refused settings; the message names the field, never a value."""


def validate_recording(body: Mapping[str, object], input_indices: Collection[int]) -> dict[str, str]:
    """``{env key: value}`` for a valid submission, else ``SettingsError``."""
    if not body:
        raise SettingsError("empty")
    unknown = sorted(set(body) - set(RECORDING_KEYS))
    if unknown:
        raise SettingsError(f"unknown key: {unknown[0]}")
    updates: dict[str, str] = {}
    for key, value in body.items():
        if key == "calendar_ics_url":
            if value != "" and not calendar_ics_fetch.is_valid_url(value):
                raise SettingsError("invalid calendar_ics_url")
            if not calendar_ics_fetch.ics_supported():
                raise SettingsError("calendar_ics_url is not supported here")
            updates[calendar_ics_fetch.ENV_KEY] = value
        elif key == "mic":
            text = "" if value is None else str(value).strip()
            if text and (isinstance(value, bool) or not text.isdigit() or int(text) not in input_indices):
                raise SettingsError("invalid mic")
            updates[RECORDING_KEYS[key]] = str(int(text)) if text else ""
        else:
            if not isinstance(value, bool):
                raise SettingsError(f"invalid {key}")
            updates[RECORDING_KEYS[key]] = "true" if value else "false"
    return updates


def apply_recording(updates: Mapping[str, str]) -> None:
    """Write every value to ``.env`` and make it live in this process (as the wizard does)."""
    with _apply_lock:
        for env_key, value in updates.items():
            set_env_var(env_key, value)
            os.environ[env_key] = value


def configured_mic(input_indices: Collection[int]) -> int | None:
    """``MIC_INPUT_DEVICE`` as an index when it is an input device now, else ``None``."""
    raw = (os.environ.get(RECORDING_KEYS["mic"]) or "").strip()
    return int(raw) if raw.isdigit() and int(raw) in input_indices else None


def whats_new(changelog: Path, version: str) -> str | None:
    """The ``## [version]`` section of CHANGELOG.md, ``None`` when absent; an unreadable file raises ``OSError``."""
    lines: list[str] = []
    inside = False
    for line in changelog.read_text(encoding="utf-8").splitlines():
        if line.startswith("## ["):
            if inside:
                break
            inside = line.startswith(f"## [{version}]")
            continue
        if inside:
            lines.append(line)
    text = "\n".join(lines).strip()
    return text or None


def apply_language(code: str, *, spoken: bool = False) -> None:
    """Save a language choice and its source together, then update the running process."""
    if not isinstance(code, str) or (code not in i18n.supported_languages() and not (spoken and code == "")):
        raise SettingsError("invalid language")
    with _apply_lock:
        if spoken:
            updates = {"CALL_LANGUAGE": code or None, "CALL_LANGUAGE_SOURCE": "user"}
        else:
            updates = {"LANGUAGE": code, "LANGUAGE_SOURCE": "user"}
            if read_env_value("CALL_LANGUAGE_SOURCE") == "app":
                # An older build wrote the app language as the call language; drop that non-choice.
                updates.update(CALL_LANGUAGE=None, CALL_LANGUAGE_SOURCE=None)
        set_env_vars(updates)
        for key, value in updates.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        i18n.clear_cache()
