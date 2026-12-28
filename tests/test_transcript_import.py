"""Fireflies transcript import: both formats, refusals with reason codes, and the session it writes."""

import datetime as dt
import json

import pytest

from oncue.core import transcript_import as ti
from oncue.core.recording_import import InvalidImportNameError
from oncue.core.recording_library import list_recording_rows, read_metadata, session_status

NOW = dt.datetime(2026, 12, 8, 9, 30, 0)

JSON_ROWS = [
    {"sentence": "Hello Robin.", "startTime": "00:00", "endTime": "00:04", "speaker_name": "Alex Test",
     "speaker_id": 0},
    {"sentence": "Hi Alex.", "startTime": "00:04", "endTime": "00:07", "speaker_name": "Robin Sample", "speaker_id": 1},
    {"sentence": "Past the hour.", "startTime": "1:02:03", "endTime": "1:02:09", "speaker_name": "Alex Test",
     "speaker_id": 0},
]
MD = (
    "# Quarterly sync\n\n**Meeting Date:** 7th Dec, 2026 - 2:00 PM\n\n---\n\n"
    "**Alex Test** *[00:00]*: Hello Robin.\n"
    "**Robin Sample** *[00:04]*: Hi Alex.\n"
    "**Alex Test** *[01:02:03]*: Past the hour.\n"
)
SEGMENTS = [
    {"start": 0, "label": "Alex Test", "text": "Hello Robin."},
    {"start": 4, "label": "Robin Sample", "text": "Hi Alex."},
    {"start": 3723, "label": "Alex Test", "text": "Past the hour."},
]


def as_json(rows):
    return json.dumps(rows).encode()


def refused(content, reason):
    with pytest.raises(ti.TranscriptImportError) as caught:
        ti.parse_transcript(content)
    assert caught.value.reason == reason


def test_json_and_markdown_give_the_same_segments():
    assert ti.parse_transcript(as_json(JSON_ROWS)).segments == SEGMENTS
    assert ti.parse_transcript(MD.encode()).segments == SEGMENTS


def test_duration_is_last_end_for_json_and_last_start_for_markdown():
    assert ti.parse_transcript(as_json(JSON_ROWS)).duration_ms == 3729_000
    assert ti.parse_transcript(MD.encode()).duration_ms == 3723_000


@pytest.mark.parametrize("stamp,seconds", [("00:59", 59), ("9:05:07", 32707), ("12:00:00", 43200), ("01:00:00", 3600)])
def test_time_forms_parse(stamp, seconds):
    row = {**JSON_ROWS[0], "startTime": stamp, "endTime": "23:59:59"}
    assert ti.parse_transcript(as_json([row])).segments[0]["start"] == seconds


@pytest.mark.parametrize("day,suffix", [(1, "st"), (2, "nd"), (3, "rd"), (11, "th"), (22, "nd"), (7, "th")])
def test_meeting_date_ordinals(day, suffix):
    md = MD.replace("7th Dec, 2026", f"{day}{suffix} Dec, 2026")
    assert ti.parse_transcript(md.encode()).started == dt.datetime(2026, 12, day, 14, 0)


@pytest.mark.parametrize("clock,hour", [("12:05 AM", 0), ("12:05 PM", 12), ("1:00 AM", 1), ("11:59 PM", 23)])
def test_meeting_date_clock_edges(clock, hour):
    md = MD.replace("2:00 PM", clock)
    started = ti.parse_transcript(md.encode()).started
    assert (started.hour, started.minute) == (hour, int(clock.split(":")[1][:2]))


@pytest.mark.parametrize("date", [
    "11st Dec, 2026 - 2:00 PM", "7th Foo, 2026 - 2:00 PM", "31st Feb, 2026 - 2:00 PM", "7th Dec, 2026 - 13:00 PM",
    "7th Dec, 2026 - 0:30 AM", "7th Dec 2026", "",
])
def test_bad_meeting_date_is_refused(date):
    refused(MD.replace("7th Dec, 2026 - 2:00 PM", date).encode(), ti.INVALID_DATE)


def test_markdown_without_a_date_still_parses_and_trailing_space_and_empty_sentences_are_ok():
    md = "# T\n\n---\n\n**A** *[00:00]*: \n**A** *[00:03]*:\n**B** *[00:05]*: spoken \r\n"
    parsed = ti.parse_transcript(md.encode())
    assert parsed.started is None and parsed.segments == [{"start": 5, "label": "B", "text": "spoken"}]
    assert parsed.duration_ms == 5000


@pytest.mark.parametrize("content,reason", [
    (b"\xff\xfe\x00bad", ti.INVALID_ENCODING),
    (b"", ti.UNKNOWN_FORMAT),
    (b"just words", ti.UNKNOWN_FORMAT),
    (b'{"sentence": "x"}', ti.UNKNOWN_FORMAT),
    (b"[1, 2", ti.INVALID_JSON),
    (b"[NaN]", ti.INVALID_JSON),
    (b"[]", ti.NO_SEGMENTS),
    (b"[1]", ti.INVALID_ELEMENT),
    (b"# T\n\nno rule here\n", ti.UNEXPECTED_LINE),
    (b"# T\n\n---\n", ti.NO_SEGMENTS),
    (b"# T\n\n---\n\n**A** *[00:00]*:\n", ti.NO_SEGMENTS),
    (b"# T\n\n---\n\n**A** *[00:00]*: x\nstray line\n", ti.UNEXPECTED_LINE),
    (b"# T\n\n---\n\n**A** *[00:61]*: x\n", ti.INVALID_TIME),
    (b"# T\n\n---\n\n**A** *[00:10]*: x\n**A** *[00:09]*: y\n", ti.TIMES_BACKWARDS),
    (b"# T\n\nsurprise\n---\n\n**A** *[00:00]*: x\n", ti.UNEXPECTED_LINE),
])
def test_refusals_carry_a_reason_code(content, reason):
    refused(content, reason)


def test_json_element_problems_are_refused():
    for field in ("sentence", "startTime", "endTime", "speaker_name", "speaker_id"):
        missing = {k: v for k, v in JSON_ROWS[0].items() if k != field}
        refused(as_json([missing]), ti.INVALID_ELEMENT)
        refused(as_json([{**JSON_ROWS[0], field: None}]), ti.INVALID_ELEMENT)
    refused(as_json([{**JSON_ROWS[0], "speaker_id": "0"}]), ti.INVALID_ELEMENT)
    refused(as_json([{**JSON_ROWS[0], "speaker_id": True}]), ti.INVALID_ELEMENT)
    refused(as_json([{**JSON_ROWS[0], "sentence": 5}]), ti.INVALID_ELEMENT)
    refused(as_json([{**JSON_ROWS[0], "speaker_name": "a\nb"}]), ti.INVALID_ELEMENT)
    refused(as_json([{**JSON_ROWS[0], "speaker_name": "  "}]), ti.INVALID_ELEMENT)


def test_json_time_problems_are_refused():
    refused(as_json([{**JSON_ROWS[0], "startTime": "5"}]), ti.INVALID_TIME)
    refused(as_json([{**JSON_ROWS[0], "startTime": "1:5:00"}]), ti.INVALID_TIME)
    refused(as_json([{**JSON_ROWS[0], "endTime": "00:xx"}]), ti.INVALID_TIME)
    refused(as_json([{**JSON_ROWS[0], "startTime": "00:09", "endTime": "00:05"}]), ti.TIMES_BACKWARDS)
    refused(as_json([JSON_ROWS[1], JSON_ROWS[0]]), ti.TIMES_BACKWARDS)
    refused(as_json([{**JSON_ROWS[0], "sentence": "   "}]), ti.NO_SEGMENTS)


def folders(sessions):
    return sorted(p.name for p in sessions.iterdir()) if sessions.exists() else []


@pytest.mark.parametrize("content", [as_json(JSON_ROWS), MD.encode()])
def test_session_lists_as_ready_with_transcript_lines(tmp_path, content):
    session = ti.create_transcript_session(content, tmp_path, "Upload name.json", NOW)
    assert session_status(session, None) == "ready"
    assert {p.name for p in session.iterdir()} == {"metadata.json", "transcript.md"}
    text = (session / "transcript.md").read_text(encoding="utf-8")
    assert "[00:00] Alex Test: Hello Robin." in text
    assert "[00:04] Robin Sample: Hi Alex." in text
    assert "[62:03] Alex Test: Past the hour." in text
    rows = list_recording_rows(tmp_path)
    assert [r["id"] for r in rows] == [session.name]


def test_markdown_metadata_uses_heading_date_and_source(tmp_path):
    session = ti.create_transcript_session(MD.encode(), tmp_path, "file.md", NOW)
    meta = read_metadata(session)
    assert meta["title"] == "Quarterly sync"
    assert meta["source"] == ti.TRANSCRIPT_IMPORT_SOURCE
    assert meta["stream_labels"] == [] and meta["duration_ms"] == 3723_000
    assert dt.datetime.fromisoformat(meta["started_at"]).astimezone().replace(tzinfo=None) == dt.datetime(
        2026, 12, 7, 14, 0)
    assert session.name.startswith("20261207-140000-")


def test_json_metadata_uses_import_time_and_file_name_title(tmp_path):
    session = ti.create_transcript_session(as_json(JSON_ROWS), tmp_path, "Weekly call.json", NOW)
    meta = read_metadata(session)
    assert meta["title"] == "Weekly call" and meta["duration_ms"] == 3729_000
    assert session.name.startswith("20261208-093000-")


@pytest.mark.parametrize("heading", ["Meeting Intelligence", "meeting intelligence", ""])
def test_placeholder_or_empty_title_falls_back_to_file_name(tmp_path, heading):
    md = MD.replace("# Quarterly sync", f"# {heading}".rstrip() if heading else "# ")
    session = ti.create_transcript_session(md.encode(), tmp_path, "Kickoff.md", NOW)
    assert read_metadata(session)["title"] == "Kickoff"


@pytest.mark.parametrize("content", [
    b"\xff", b"junk", b"[]", b"# T\n\n---\n", b"# T\n\n---\n\n**A** *[00:09]*: x\n**A** *[00:01]*: y\n",
])
def test_refused_file_leaves_no_folder(tmp_path, content):
    with pytest.raises(ti.TranscriptImportError):
        ti.create_transcript_session(content, tmp_path, "a.md", NOW)
    assert folders(tmp_path) == []


def test_unsafe_name_is_refused_and_leaves_no_folder(tmp_path):
    with pytest.raises(InvalidImportNameError):
        ti.create_transcript_session(MD.encode(), tmp_path, "../a.md", NOW)
    assert folders(tmp_path) == []


def test_write_failure_removes_only_the_new_folder(tmp_path, monkeypatch):
    keep = tmp_path / "20261101-100000"
    keep.mkdir()
    (keep / "transcript.md").write_text("old", encoding="utf-8")
    real = ti._write_private
    calls = []

    def flaky(target, text):
        calls.append(target.name)
        if target.name == "transcript.md":
            raise OSError("disk full")
        real(target, text)

    monkeypatch.setattr(ti, "_write_private", flaky)
    with pytest.raises(OSError, match="disk full"):
        ti.create_transcript_session(MD.encode(), tmp_path, "a.md", NOW)
    assert calls == ["metadata.json", "transcript.md"]
    assert folders(tmp_path) == ["20261101-100000"]
    assert (keep / "transcript.md").read_text(encoding="utf-8") == "old"
