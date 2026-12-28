"""In-memory calendar items that may name a call, from ``"shell"`` (HTTP) and ``"ics"``; never on disk."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from oncue.core.config import calendar_context_enabled

logger = logging.getLogger(__name__)

CALL_HOSTS = ("teams.microsoft.com", "meet.google.com", "zoom.us", "meet.proton.me")
MAX_AGE_S = {"shell": 120.0, "ics": 600.0}
WINDOW = timedelta(minutes=10)
MAX_ITEMS = 50
MAX_TITLE = 300
_ITEM_FIELDS = {"title", "start", "end", "service"}


class CalendarItemError(ValueError):
    """A refused item list; the message never holds a value."""


@dataclass(frozen=True)
class CalendarItem:
    title: str
    start: datetime
    end: datetime
    service: str


_lock = threading.Lock()
_held: dict[str, tuple[datetime, list[CalendarItem]]] = {}


def _aware(value: object, field: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value)  # type: ignore[arg-type]
    except (TypeError, ValueError) as exc:
        raise CalendarItemError(f"{field} is not an ISO 8601 datetime") from exc
    if parsed.utcoffset() is None:
        raise CalendarItemError(f"{field} needs a time zone")
    return parsed


def parse_items(raw: object) -> list[CalendarItem]:
    if not isinstance(raw, list) or len(raw) > MAX_ITEMS:
        raise CalendarItemError(f"items must be a list of at most {MAX_ITEMS}")
    items = []
    for entry in raw:
        if not isinstance(entry, Mapping) or set(entry) != _ITEM_FIELDS:
            raise CalendarItemError("an item needs exactly title, start, end and service")
        if not all(isinstance(entry[k], str) for k in ("title", "service")) or len(entry["title"]) > MAX_TITLE:
            raise CalendarItemError("invalid title or service")
        start, end = _aware(entry["start"], "start"), _aware(entry["end"], "end")
        items.append(CalendarItem(entry["title"], start, end, entry["service"]))
    return items


def set_items(
    source: str,
    items: list[CalendarItem],
    *,
    now: datetime | None = None,
    enabled: Callable[[], bool] = calendar_context_enabled,
) -> bool:
    if source not in MAX_AGE_S:
        raise ValueError("unknown source")
    with _lock:
        if not enabled():
            return False
        _held[source] = (now or datetime.now(UTC), list(items))
    logger.info("Calendar context: %d item(s) from %s", len(items), source)
    return True


def clear() -> None:
    with _lock:
        _held.clear()


def clear_source(source: str) -> None:
    if source not in MAX_AGE_S:
        raise ValueError("unknown source")
    with _lock:
        _held.pop(source, None)


def pick_call_item(items: list[CalendarItem], now: datetime) -> CalendarItem | None:
    near = [i for i in items if i.service in CALL_HOSTS and abs(i.start - now) <= WINDOW]
    return min(near, key=lambda i: abs(i.start - now), default=None)


def current(
    now: datetime | None = None, *, enabled: Callable[[], bool] = calendar_context_enabled
) -> CalendarItem | None:
    if not enabled():
        clear()
        return None
    moment = now or datetime.now(UTC)
    with _lock:
        fresh = [i for s, (f, i) in _held.items() if timedelta(0) <= moment - f <= timedelta(seconds=MAX_AGE_S[s])]
    return pick_call_item([item for items in fresh for item in items], moment)
