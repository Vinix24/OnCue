"""The AI service a recording is bound to, as stored in its session folder (ADR-013).

``ai_choice.json`` holds ``{"explicit": false}`` (nothing chosen: the per-task settings and the default at
the time apply) or ``{"explicit": true, "id": <service id or null>, "tier": <tier at start or null>}``.
Only an explicit choice overrides the settings; an explicit ``null`` means the recording is not summarised.
The file holds no key and no address.

A missing file is an old recording (behaves as before). A file that exists but cannot be read raises
``AIChoiceError``: it is never treated as "not explicit".
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any

from oncue.core import ai_services

FILE_NAME = "ai_choice.json"
_TIERS = ("local", "tenant", "public")


class AIChoiceError(ValueError):
    """The stored choice is unreadable or malformed. The message names no key or address."""


def is_valid(data: Any) -> bool:
    if not isinstance(data, dict):
        return False
    if data.get("explicit") is False:
        return set(data) == {"explicit"}
    if data.get("explicit") is not True or set(data) != {"explicit", "id", "tier"}:
        return False
    if data["id"] is None:
        return data["tier"] is None
    return isinstance(data["id"], str) and bool(data["id"]) and data["tier"] in _TIERS


def read_choice(session_dir: Path) -> dict[str, Any] | None:
    """The stored choice; ``None`` when there is no file (an old recording). Unreadable raises ``AIChoiceError``."""
    path = Path(session_dir) / FILE_NAME
    try:
        if path.is_symlink():
            raise AIChoiceError("the AI service choice of this recording is unreadable")
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        raise AIChoiceError("the AI service choice of this recording is unreadable") from exc
    if not is_valid(data):
        raise AIChoiceError("the AI service choice of this recording is unreadable")
    return data


NOT_EXPLICIT: dict[str, Any] = {"explicit": False}

def choice_from_message(msg: dict[str, Any]) -> dict[str, Any]:
    """Key absent: not explicit; ``null``: "None"; a string: that service id with its tier now.

    Any other value, an unknown id or an unreadable register raises ``AIChoiceError`` (the start is refused).
    """
    if "ai_service" not in msg:
        return dict(NOT_EXPLICIT)
    value = msg["ai_service"]
    if value is None:
        return {"explicit": True, "id": None, "tier": None}
    if not isinstance(value, str) or not value:
        raise AIChoiceError("the AI service of this start is not a service id")
    try:
        service = ai_services.get(value)
    except ai_services.AIServicesError as exc:
        raise AIChoiceError("the AI services cannot be read") from exc
    if service is None:
        raise AIChoiceError("the AI service of this start does not exist")
    return {"explicit": True, "id": value, "tier": ai_services.tier_of_service(service)}


def write_choice(session_dir: Path, choice: dict[str, Any]) -> None:
    """Store ``choice`` atomically, owner-only; ``AIChoiceError`` for an invalid choice, symlink or failed write."""
    if not is_valid(choice):
        raise AIChoiceError("the AI service choice of this recording is not valid")
    directory = Path(session_dir)
    target = directory / FILE_NAME
    tmp_name: str | None = None
    try:
        if target.is_symlink():
            raise AIChoiceError("the AI service choice of this recording cannot be stored")
        fd, tmp_name = tempfile.mkstemp(dir=directory, prefix=f"{FILE_NAME}.", suffix=".tmp")  # 0600, exclusive
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(choice, allow_nan=False))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, target)
    except OSError as exc:
        if tmp_name is not None:
            Path(tmp_name).unlink(missing_ok=True)
        raise AIChoiceError("the AI service choice of this recording cannot be stored") from exc
