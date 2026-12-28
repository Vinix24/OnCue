"""A recording is named after the calendar item that matches at its start (F3)."""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime, timedelta

import numpy as np
import pytest

from oncue.audio import recorder as rec
from oncue.audio.recorder import AudioRecorder, calendar_title_now, start_session_recording, stop_session_recording
from oncue.core import calendar_context as cc
from oncue.core.recording_library import RENAME_TITLE_MAX_CHARS, rename_recording, session_summary

TITLE = "Synthetic intro call"


def _holder(monkeypatch, title: str | None, enabled: bool = True) -> None:
    now = datetime.now(UTC)
    monkeypatch.setenv("CALENDAR_CONTEXT_ENABLED", "true" if enabled else "false")
    monkeypatch.setattr(cc, "_held", {})
    if title is not None:
        cc.set_items("shell", [cc.CalendarItem(title, now, now + timedelta(minutes=30), "zoom.us")], now=now)
    if not enabled:
        monkeypatch.setenv("CALENDAR_CONTEXT_ENABLED", "false")


def _record(tmp_path):
    start_session_recording("20300107-140200-aaaa", tmp_path, flush_seconds=1.0)
    rec.get_active_recorder().write_chunk("mic", np.zeros(1600, dtype=np.float32), 0)
    return stop_session_recording()


def _meta(path) -> dict:
    return json.loads((path / "metadata.json").read_text(encoding="utf-8"))


def _row(path):
    return session_summary(path, {"summary": {}}, "en")


def test_fresh_item_names_the_recording(tmp_path, monkeypatch) -> None:
    _holder(monkeypatch, TITLE)
    path = _record(tmp_path)
    assert _meta(path)["title"] == TITLE
    assert _row(path)["title"] == TITLE


def test_no_item_gives_no_title(tmp_path, monkeypatch) -> None:
    _holder(monkeypatch, None)
    path = _record(tmp_path)
    assert "title" not in _meta(path)
    assert _row(path)["title"] != TITLE


def test_switch_off_gives_no_title(tmp_path, monkeypatch) -> None:
    _holder(monkeypatch, TITLE, enabled=True)
    monkeypatch.setenv("CALENDAR_CONTEXT_ENABLED", "false")
    path = _record(tmp_path)
    assert "title" not in _meta(path)


def test_rename_after_recording_wins(tmp_path, monkeypatch) -> None:
    _holder(monkeypatch, TITLE)
    path = _record(tmp_path)
    assert rename_recording(tmp_path, path.name, "My own name") == "My own name"
    assert _meta(path)["title"] == "My own name"


def test_failing_lookup_still_starts_without_title(tmp_path, monkeypatch) -> None:
    def boom(*_a, **_k):
        raise RuntimeError("lookup failed")

    monkeypatch.setattr(cc, "current", boom)
    path = _record(tmp_path)
    assert "title" not in _meta(path)
    assert (path / "mic.wav").exists()


def test_title_is_cut_and_cleaned(tmp_path) -> None:
    r = AudioRecorder("s1", tmp_path, title="x" * (RENAME_TITLE_MAX_CHARS + 50))
    r.finalize()
    assert _meta(tmp_path / "s1")["title"] == "x" * RENAME_TITLE_MAX_CHARS
    r = AudioRecorder("s2", tmp_path, title="  a\x00b\x7fc\nd  ")
    r.finalize()
    assert _meta(tmp_path / "s2")["title"] == "abcd"


@pytest.mark.parametrize("raw", ["", "   ", "\x00\x01\n\t", "\x7f ", None, 5])
def test_empty_after_cleaning_gives_no_title(tmp_path, raw) -> None:
    r = AudioRecorder("s3", tmp_path, title=raw)
    r.finalize()
    assert "title" not in _meta(tmp_path / "s3")


def test_no_title_in_logs(tmp_path, monkeypatch, caplog) -> None:
    _holder(monkeypatch, TITLE)
    with caplog.at_level(logging.DEBUG):
        _record(tmp_path)
        assert calendar_title_now() == TITLE
    assert "calendar name used" in caplog.text
    assert TITLE not in caplog.text

    def boom(*_a, **_k):
        raise RuntimeError(TITLE)

    caplog.clear()
    monkeypatch.setattr(cc, "current", boom)
    with caplog.at_level(logging.DEBUG):
        assert calendar_title_now() is None
    assert TITLE not in caplog.text
