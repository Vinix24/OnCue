"""Wiring of the ICS parser: handler registration, off-loop run, per-source clear; synthetic data only."""

from __future__ import annotations

import asyncio
import threading
from datetime import UTC, datetime, timedelta

import pytest

from oncue.core import calendar_context as cc
from oncue.core import calendar_ics_fetch as cf
from oncue.core import calendar_ics_parse as cp

SECRET = "https://calendar.example.test/private/tok3n-xyz.ics?key=s3cret"
CAL_HEAD = "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//example//EN\r\n"


@pytest.fixture
def wiring(monkeypatch):
    monkeypatch.setattr(cf, "_handler", None)
    monkeypatch.setattr(cc, "_held", {})
    monkeypatch.setenv("CALENDAR_CONTEXT_ENABLED", "true")
    return monkeypatch


def test_no_handler_off_windows_or_without_the_libraries(wiring):
    wiring.setattr(cf, "ics_supported", lambda: False)
    assert cp.register_handler() is False and cf._handler is None
    wiring.setattr(cf, "ics_supported", lambda: True)
    wiring.setattr(cp, "libraries_available", lambda: False)
    assert cp.register_handler() is False and cf._handler is None


def test_handler_registered_on_windows_with_the_libraries(wiring):
    wiring.setattr(cf, "ics_supported", lambda: True)
    wiring.setattr(cp, "libraries_available", lambda: True)
    assert cp.register_handler() is True and cf._handler is cp.handle_ics


def test_handler_runs_off_the_event_loop(wiring):
    seen = {}
    wiring.setattr(cf, "ics_supported", lambda: True)
    wiring.setenv(cf.ENV_KEY, SECRET)
    cf.register_handler(lambda text, url: seen.update(thread=threading.get_ident(), text=text, url=url))

    async def go():
        async def fetch(url):
            return "text"

        task = asyncio.create_task(cf.run_loop(interval_s=3600, fetch=fetch))
        await asyncio.sleep(0.2)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        return threading.get_ident()

    main = asyncio.run(go())
    assert seen["text"] == "text" and seen["url"] == SECRET and seen["thread"] != main


def test_handle_ics_holds_the_items_and_the_switch_still_wins(wiring):
    pytest.importorskip("icalendar")
    pytest.importorskip("recurring_ical_events")
    start = (datetime.now(UTC) + timedelta(minutes=5)).strftime("%Y%m%dT%H%M%S")
    stamp = "DTSTAMP:20300101T000000Z"
    body = f"BEGIN:VEVENT\r\nUID:h@example.test\r\n{stamp}\r\nDTSTART:{start}Z\r\nSUMMARY:Held call\r\n"
    text = CAL_HEAD + body + "LOCATION:https://zoom.us/j/1\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
    wiring.setattr(cf, "ics_supported", lambda: True)
    wiring.setenv(cf.ENV_KEY, SECRET)
    cp.handle_ics(text, SECRET)
    assert cc.current().title == "Held call"
    wiring.setenv("CALENDAR_CONTEXT_ENABLED", "false")
    cc._held.clear()
    cp.handle_ics(text, SECRET)
    assert cc._held == {}


def test_clear_source_drops_one_source_and_refuses_an_unknown_one(wiring):
    now = datetime.now(UTC)
    cc.set_items("ics", [cc.CalendarItem("a", now, now, "zoom.us")])
    cc.set_items("shell", [cc.CalendarItem("b", now, now, "zoom.us")])
    cc.clear_source("ics")
    assert set(cc._held) == {"shell"}
    with pytest.raises(ValueError):
        cc.clear_source("other")


def _items():
    now = datetime.now(UTC)
    return [cc.CalendarItem("Old name", now, now + timedelta(minutes=30), "zoom.us")]


@pytest.mark.parametrize("change", ["removed", "replaced"])
def test_link_changed_during_the_parse_stores_nothing(wiring, change):
    wiring.setattr(cf, "ics_supported", lambda: True)
    wiring.setenv(cf.ENV_KEY, SECRET)

    def parse(text, now):
        if change == "removed":
            wiring.delenv(cf.ENV_KEY)
        else:
            wiring.setenv(cf.ENV_KEY, "https://other.example.test/private/n3w.ics")
        return _items()

    wiring.setattr(cp, "items_from_ics", parse)
    cp.handle_ics("text", SECRET)
    assert "ics" not in cc._held


def test_unchanged_link_stores_the_items_and_no_link_stores_nothing(wiring):
    wiring.setattr(cf, "ics_supported", lambda: True)
    wiring.setattr(cp, "items_from_ics", lambda text, now: _items())
    wiring.delenv(cf.ENV_KEY, raising=False)
    cp.handle_ics("text", SECRET)
    assert "ics" not in cc._held
    wiring.setenv(cf.ENV_KEY, SECRET)
    cp.handle_ics("text", SECRET)
    assert [i.title for i in cc._held["ics"][1]] == ["Old name"]


def test_link_already_different_when_the_handler_runs_stores_nothing(wiring):
    # The window between the loop's check and the handler: the fetch used SECRET, the link is another one now.
    wiring.setattr(cf, "ics_supported", lambda: True)
    wiring.setattr(cp, "items_from_ics", lambda text, now: _items())
    wiring.setenv(cf.ENV_KEY, "https://other.example.test/private/n3w.ics")
    cp.handle_ics("text", SECRET)
    assert cc._held == {}


def test_late_handler_after_clear_source_leaves_the_holder_empty(wiring):
    # recording_save changes the environment, then clears the source; a late handler must not refill it.
    wiring.setattr(cf, "ics_supported", lambda: True)
    wiring.setattr(cp, "items_from_ics", lambda text, now: _items())
    wiring.setenv(cf.ENV_KEY, SECRET)
    cp.handle_ics("text", SECRET)
    assert "ics" in cc._held
    wiring.setenv(cf.ENV_KEY, "https://other.example.test/private/n3w.ics")
    cc.clear_source("ics")
    cp.handle_ics("text", SECRET)
    assert cc._held == {}
