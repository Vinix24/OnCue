"""The ICS parser and its wiring: only title, start, end and service leave it; synthetic calendars only."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta

import pytest

from oncue.core import calendar_context as cc
from oncue.core import calendar_ics_parse as cp

needs_libs = pytest.mark.skipif(
    not cp.libraries_available(), reason="icalendar and recurring-ical-events (windows extra) are not installed"
)
SECRET = "https://calendar.example.test/private/tok3n-xyz.ics?key=s3cret"
ZOOM = "https://us02web.zoom.us/j/123?pwd=s3cret-pass"
CAL_HEAD = "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//example//EN\r\n"
FETCHED = datetime(2030, 1, 15, 9, 0, tzinfo=UTC)  # a Tuesday


def event(start: str, *, uid="e1", summary="Intro call", where=ZOOM, extra="", tz="UTC", end=None) -> str:
    stamp = f"DTSTART;TZID={tz}:{start}" if tz != "UTC" else f"DTSTART:{start}Z"
    stop = "" if end is None else (f"DTEND;TZID={tz}:{end}\r\n" if tz != "UTC" else f"DTEND:{end}Z\r\n")
    location = f"LOCATION:{where}\r\n" if where else ""
    head = f"BEGIN:VEVENT\r\nUID:{uid}@example.test\r\nDTSTAMP:20300101T000000Z\r\n"
    return f"{head}{stamp}\r\n{stop}SUMMARY:{summary}\r\n{location}{extra}END:VEVENT\r\n"


def parse(*events: str, fetched=FETCHED) -> list[cc.CalendarItem]:
    return cp.items_from_ics(CAL_HEAD + "".join(events) + "END:VCALENDAR\r\n", fetched)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("https://us02web.zoom.us/j/1", "zoom.us"),
        ("join: https://zoom.us/j/1.", "zoom.us"),
        ("HTTPS://MEET.GOOGLE.COM/abc", "meet.google.com"),
        ("https://teams.microsoft.com/l/meetup-join/x", "teams.microsoft.com"),
        ('<a href="https://meet.proton.me/room">x</a>', "meet.proton.me"),
        ("https://zoom.us:443/j/1", "zoom.us"),
        ("see https://example.com then https://zoom.us/j/1", "zoom.us"),
        ("https://zoom.us.example.com/j/1", None),
        ("https://notzoom.us/j/1", None),
        ("https://example.com/?u=zoom.us", None),
        ("https://example.com/zoom.us", None),
        ("https://zoom.us@example.com/j/1", None),
        ("zoom.us/j/1", None),
        ("", None),
    ],
)
def test_call_service_host_rule(text, expected):
    assert cp.call_service(text) == expected
    assert set(cp.CALL_HOSTS) == set(cc.CALL_HOSTS)


@needs_libs
def test_weekly_event_and_exdate_on_today():
    weekly = "RRULE:FREQ=WEEKLY;BYDAY=TU\r\n"
    assert [i.service for i in parse(event("20300101T090500", extra=weekly))] == ["zoom.us"]
    assert parse(event("20300101T090500", extra=weekly + "EXDATE:20300115T090500Z\r\n")) == []


@needs_libs
def test_moved_occurrence_lands_at_its_new_time():
    master = event("20300101T150000", extra="RRULE:FREQ=WEEKLY;BYDAY=TU\r\n")
    moved = event("20300115T091000", extra="RECURRENCE-ID:20300115T150000Z\r\n")
    got = parse(master, moved)
    assert [i.start for i in got] == [datetime(2030, 1, 15, 9, 10, tzinfo=UTC)]


@needs_libs
@pytest.mark.parametrize(("day", "utc_hour"), [(15, 9), (16, 8)])
def test_windows_zone_name_gets_the_right_offset(day, utc_hour):
    month = 1 if day == 15 else 7
    local = f"2030{month:02d}{day:02d}T{utc_hour + (1 if month == 1 else 2):02d}0000"
    got = parse(
        event(local, tz="W. Europe Standard Time"), fetched=datetime(2030, month, day, utc_hour - 1, 55, tzinfo=UTC)
    )
    assert [i.start for i in got] == [datetime(2030, month, day, utc_hour, 0, tzinfo=UTC)]
    assert got[0].start.utcoffset() == timedelta(0)


@needs_libs
def test_drops_without_link_all_day_and_unknown_zone_but_keeps_the_rest():
    all_day = (
        "BEGIN:VEVENT\r\nUID:d@example.test\r\nDTSTAMP:20300101T000000Z\r\nDTSTART;VALUE=DATE:20300115\r\nSUMMARY:Day\r\nLOCATION:"
        + ZOOM
        + "\r\nEND:VEVENT\r\n"
    )
    got = parse(
        event("20300115T091000", uid="a", where=""),
        all_day,
        event("20300115T101000", uid="b", tz="Nowhere Standard Time"),
        event("20300115T091500", uid="c", summary="Kept"),
    )
    assert [i.title for i in got] == ["Kept"]


@needs_libs
@pytest.mark.parametrize(
    "text", ["", "not an ics", "BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nDTSTART:zzz\r\n", "\x00\xff" * 50]
)
def test_broken_text_gives_nothing_and_logs_a_kind_only(text, caplog):
    caplog.set_level(logging.DEBUG)
    assert cp.items_from_ics(text, FETCHED) == []
    assert "invalid_ics" in caplog.text and "VCALENDAR" not in caplog.text and "zzz" not in caplog.text


@needs_libs
def test_output_has_only_title_start_end_and_service(caplog):
    caplog.set_level(logging.DEBUG)
    got = parse(
        event(
            "20300115T091000",
            end="20300115T094000",
            summary="Plan\x07ning " + "x" * 400,
            where=f"Room 4 {ZOOM}",
            extra="DESCRIPTION:SECRET-NOTES s3cret\r\nATTENDEE:mailto:ann@example.test\r\n",
        )
    )
    assert len(got) == 1 and set(vars(got[0])) == {"title", "start", "end", "service"}
    assert got[0].title.startswith("Planning x") and len(got[0].title) == cc.MAX_TITLE and "\x07" not in got[0].title
    assert got[0].end - got[0].start == timedelta(minutes=30)
    dump = repr(got) + caplog.text
    assert not any(bit in dump for bit in ("SECRET-NOTES", "s3cret", "zoom.us/j", "Room 4", "ann@example"))


@needs_libs
def test_link_in_description_or_url_and_each_look_alike():
    assert parse(event("20300115T091000", where="", extra=f"DESCRIPTION:Join {ZOOM}\r\n"))[0].service == "zoom.us"
    assert (
        parse(event("20300115T091000", where="", extra="URL:https://meet.google.com/abc\r\n"))[0].service
        == "meet.google.com"
    )
    for fake in ("https://zoom.us.example.com/j/1", "https://notzoom.us/j/1", "https://example.com/?u=zoom.us"):
        assert parse(event("20300115T091000", where=fake)) == []


@needs_libs
@pytest.mark.parametrize(("minutes", "kept"), [(-10, True), (20, True), (-11, False), (21, False)])
def test_window_edges(minutes, kept):
    start = (FETCHED + timedelta(minutes=minutes)).strftime("%Y%m%dT%H%M%S")
    assert bool(parse(event(start))) is kept
