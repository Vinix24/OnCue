"""First-start setup state for the notetaker.

The privacy acceptance and completion live in one small JSON file under the
writable app-support tree (``data/first_start.json``). It holds personal data
about the user's choices, so it is written atomically with ``0600``. Reads are
fail-closed: a missing, corrupt or unreadable file means "not set up".
"""

from __future__ import annotations

import datetime as _dt
import json
import logging
import os
import tempfile
import threading
from dataclasses import dataclass, replace
from pathlib import Path

from oncue.core.paths import resolve_app_path

logger = logging.getLogger(__name__)

#: Bump when the privacy text changes; an older acceptance no longer counts.
PRIVACY_VERSION = 1
#: Relative to the writable app-support base.
STATE_RELATIVE_PATH = "data/first_start.json"


class FirstStartError(Exception):
    """The state could not be written or the requested transition is invalid."""


class PrivacyNotAcceptedError(FirstStartError):
    """Completion was requested before the privacy statement was accepted."""


@dataclass(frozen=True)
class FirstStartState:
    """The stored first-start facts; missing fields are ``None``."""

    privacy_version: int | None = None
    privacy_accepted_at: str | None = None
    completed_at: str | None = None

    @property
    def privacy_accepted(self) -> bool:
        """True when the current privacy version was accepted."""
        return self.privacy_version == PRIVACY_VERSION and bool(self.privacy_accepted_at)

    @property
    def completed(self) -> bool:
        """Finished and accepted. Completion without an acceptance is not a pass."""
        return self.privacy_accepted and bool(self.completed_at)


# The endpoints run in FastAPI's worker threads; the read-modify-write in
# accept_privacy/mark_completed must be atomic with respect to each other.
_write_lock = threading.Lock()


def default_path() -> Path:
    """The production location of the state file."""
    return resolve_app_path(STATE_RELATIVE_PATH)


def _utc_now() -> str:
    return _dt.datetime.now(_dt.UTC).isoformat()


def _parse_timestamp(value: object) -> str | None:
    """A valid ISO-8601 timestamp in UTC, or ``None`` (fail-closed)."""
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = _dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(_dt.UTC).isoformat()


def read_state(path: str | Path | None = None) -> FirstStartState:
    """Read the stored state; missing or unusable reads mean "not set up"."""
    target = Path(path) if path is not None else default_path()
    try:
        raw = target.read_text(encoding="utf-8")
    except FileNotFoundError:
        return FirstStartState()
    except OSError as exc:
        logger.warning("Could not read first-start state %s: %s", target, exc)
        return FirstStartState()
    try:
        data = json.loads(raw)
    except ValueError as exc:
        logger.warning("Ignoring unreadable first-start state %s: %s", target, exc)
        return FirstStartState()
    if not isinstance(data, dict):
        logger.warning("Ignoring first-start state %s: not a JSON object", target)
        return FirstStartState()
    version = data.get("privacy_version")
    if not isinstance(version, int) or isinstance(version, bool):
        version = None
    return FirstStartState(
        privacy_version=version,
        privacy_accepted_at=_parse_timestamp(data.get("privacy_accepted_at")),
        completed_at=_parse_timestamp(data.get("completed_at")),
    )


def is_complete(state: FirstStartState) -> bool:
    """The recording gate: finished and the current privacy text accepted."""
    return state.completed


def _write_state(path: Path, state: FirstStartState) -> None:
    """Atomically replace ``path`` with ``state`` at mode ``0600``."""
    parent = path.parent
    parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "privacy_version": state.privacy_version,
        "privacy_accepted_at": state.privacy_accepted_at,
        "completed_at": state.completed_at,
    }
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=parent)
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except Exception:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def accept_privacy(path: str | Path | None = None) -> FirstStartState:
    """Record acceptance of the current privacy version; keep any completion."""
    target = Path(path) if path is not None else default_path()
    with _write_lock:
        state = read_state(target)
        updated = replace(state, privacy_version=PRIVACY_VERSION, privacy_accepted_at=_utc_now())
        _write_state(target, updated)
        return updated


def mark_completed(path: str | Path | None = None) -> FirstStartState:
    """Set ``completed_at``; refuses when the privacy statement is not accepted."""
    target = Path(path) if path is not None else default_path()
    with _write_lock:
        state = read_state(target)
        if not state.privacy_accepted:
            raise PrivacyNotAcceptedError("privacy statement not accepted")
        updated = replace(state, completed_at=_utc_now())
        _write_state(target, updated)
        return updated
