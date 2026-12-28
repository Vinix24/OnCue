"""Turn fetched ICS text into call items; only title, start, end and service ever leave this module.

DESCRIPTION, LOCATION, attendees and the call link are read to find the service and then dropped.
Needs the ``windows`` extra (``icalendar``, ``recurring-ical-events``); see ``libraries_available``.
"""

from __future__ import annotations

import importlib
import logging
import re
import unicodedata
from datetime import UTC, datetime, timedelta
from urllib.parse import urlsplit

from oncue.core import calendar_context, calendar_ics_fetch
from oncue.core.calendar_context import CALL_HOSTS, MAX_ITEMS, MAX_TITLE, CalendarItem

logger = logging.getLogger(__name__)

WINDOW_BEFORE = timedelta(minutes=10)
WINDOW_AFTER = timedelta(minutes=20)
_URL = re.compile(r"https?://[^\s<>\"'()\[\]]+", re.IGNORECASE)
_DROPPED_CATEGORIES = {"Cc", "Zl", "Zp"}


def libraries_available() -> bool:
    try:
        for name in ("icalendar", "recurring_ical_events"):
            importlib.import_module(name)
    except ImportError:
        return False
    return True


def call_service(text: str) -> str | None:
    """The canonical call host of the first link in ``text`` whose host is, or is a subdomain of, one of them."""
    for match in _URL.finditer(text):
        try:
            host = (urlsplit(match.group()).hostname or "").rstrip(".")
        except ValueError:
            continue
        for canonical in CALL_HOSTS:
            if host == canonical or host.endswith("." + canonical):
                return canonical
    return None


def clean_summary(value: object) -> str:
    text = "".join(c for c in str(value) if unicodedata.category(c) not in _DROPPED_CATEGORIES)
    return text.strip()[:MAX_TITLE]


def _service_of(event) -> str | None:
    for key in ("LOCATION", "URL", "DESCRIPTION"):
        value = event.get(key)
        if value is not None and (service := call_service(str(value))):
            return service
    return None


def _aware(value: object) -> datetime | None:
    """A time with a resolved zone; a date (all-day) or a time that is naive (unknown TZID, floating) gives None."""
    if isinstance(value, datetime) and value.utcoffset() is not None:
        return value.astimezone(UTC)
    return None


def _item(event, low: datetime, high: datetime) -> CalendarItem | None:
    start = _aware(event["DTSTART"].dt) if "DTSTART" in event else None
    if start is None or not low <= start <= high:
        return None
    if (service := _service_of(event)) is None:
        return None
    # The end only informs; the pick rule uses the start, so a missing or unusable end falls back to it.
    end = _aware(event.end) if event.get("DTEND") is not None or event.get("DURATION") is not None else None
    return CalendarItem(clean_summary(event.get("SUMMARY", "")), start, end if end and end >= start else start, service)


def items_from_ics(text: str, fetched_at: datetime) -> list[CalendarItem]:
    """Call items starting from 10 minutes before to 20 minutes after ``fetched_at``; never raises."""
    try:
        import icalendar
        import recurring_ical_events

        if fetched_at.utcoffset() is None:
            raise ValueError("fetched_at needs a time zone")
        low, high = fetched_at.astimezone(UTC) - WINDOW_BEFORE, fetched_at.astimezone(UTC) + WINDOW_AFTER
        calendar = icalendar.Calendar.from_ical(text)
        # One minute wider so that an event on either edge is returned; the exact edge is checked in _item.
        events = recurring_ical_events.of(calendar).between(low - timedelta(minutes=1), high + timedelta(minutes=1))
        items = []
        for event in events:
            try:
                if (item := _item(event, low, high)) is not None:
                    items.append(item)
            except Exception:  # vnx-silent-except: one unreadable event is dropped, the others stay
                logger.warning("Calendar link parse: an event was dropped (kind: unreadable_event)")
        return sorted(items, key=lambda i: i.start)[:MAX_ITEMS]
    except Exception:  # vnx-silent-except: a broken calendar gives no items; only a kind is logged, never content
        logger.warning("Calendar link parse failed (kind: invalid_ics)")
        return []


def handle_ics(text: str, url: str) -> None:
    """The fetch loop's handler: parse, then hold the items only while ``url`` is still the current link."""
    items = items_from_ics(text, datetime.now(UTC))
    # The check runs under the holder lock, the same lock clear_source takes; recording_save changes the
    # environment before it calls clear_source.
    calendar_context.set_items("ics", items, enabled=lambda: calendar_ics_fetch.current_link() == url)


def register_handler() -> bool:
    """Register ``handle_ics`` on Windows when both libraries import; otherwise the loop stays dormant."""
    if not calendar_ics_fetch.ics_supported():
        return False
    if not libraries_available():
        logger.info("Calendar link: the calendar libraries are not installed; nothing is fetched")
        return False
    calendar_ics_fetch.register_handler(handle_ics)
    return True
