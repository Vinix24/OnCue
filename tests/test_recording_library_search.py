"""Library search, automatic titles, rename and the type mapping (recording_library) on a temp sessions dir."""

from __future__ import annotations

import datetime as _dt
import json
import os
from pathlib import Path

import pytest

from oncue.core import recording_library as lib

LINE = "[00:03] Other: we need a quote before Friday"


def _session(base: Path, name: str, transcript: str | None = None, metadata: dict | None = None) -> Path:
    path = base / name
    path.mkdir()
    (path / "transcript.md").write_text(transcript if transcript is not None else "[00:01] Me: hello\n" + LINE + "\n")
    if metadata is not None:
        (path / "metadata.json").write_text(json.dumps(metadata))
    return path


@pytest.fixture
def sessions(tmp_path: Path) -> Path:
    base = tmp_path / "sessions"
    base.mkdir()
    return base


@pytest.mark.parametrize(
    ("metadata", "expected"),
    [
        ({"prospect_source": "audiotee_call", "stream_labels": ["prospect", "self"]}, "call"),
        ({"stream_labels": ["self"]}, "self"),
        ({"stream_labels": ["prospect", "self"], "failed_streams": {"prospect": "never started"}}, "self"),
        ({"prospect_source": "unknown-value", "stream_labels": ["prospect", "self"]}, "meeting"),
        (None, "meeting"),
    ],
)
def test_recording_type_from_metadata(metadata, expected) -> None:
    assert lib.recording_type(metadata) == expected


@pytest.mark.parametrize(
    ("rec_type", "lang", "expected"),
    [
        ("call", "en", "Call 20 Nov, 19:11"),
        ("self", "en", "Recording 20 Nov, 19:11"),
        ("call", "nl", "Belgesprek 20 nov, 19:11"),
        ("self", "nl", "Opname 20 nov, 19:11"),
    ],
)
def test_auto_title_per_type(rec_type, lang, expected) -> None:
    assert lib.auto_title(rec_type, _dt.datetime(2026, 11, 20, 19, 11), lang) == expected


def test_rows_use_own_title_else_auto_title_without_a_phone_number(sessions: Path) -> None:
    _session(sessions, "20261120-191100", metadata={"title": "Planning"})
    _session(sessions, "20261120-085800", metadata={"stream_labels": ["self"], "phone_number": "+31612345678"})
    titles = {r["id"]: r["title"] for r in lib.library_rows(sessions, "en")}
    assert titles == {"20261120-191100": "Planning", "20261120-085800": "Recording 20 Nov, 08:58"}


def test_search_title_hit_and_transcript_hit_with_the_line(sessions: Path) -> None:
    _session(sessions, "20261110-090000", metadata={"title": "Quote review"}, transcript="[00:01] Me: nothing here\n")
    _session(sessions, "20261111-090000")
    _session(sessions, "20261112-090000", transcript="[00:01] Me: unrelated\n")
    rows = lib.library_rows(sessions, "en", "QUOTE")
    assert [r["id"] for r in rows] == ["20261111-090000", "20261110-090000"]
    assert rows[0]["match"] == {"line_no": 1, "line": LINE.strip()}
    assert rows[1]["match"] is None
    assert lib.library_rows(sessions, "en", "zzzz") == []
    assert "match" not in lib.library_rows(sessions, "en", "  ")[0]


def test_search_skips_a_symlinked_transcript_without_hiding_other_hits(sessions: Path, tmp_path: Path) -> None:
    outside = tmp_path / "secret.md"
    outside.write_text("quote in a file outside the session\n")
    bad = _session(sessions, "20261110-090000", transcript="x\n")
    (bad / "transcript.md").unlink()
    (bad / "transcript.md").symlink_to(outside)
    _session(sessions, "20261111-090000")
    assert [r["id"] for r in lib.library_rows(sessions, "en", "quote")] == ["20261111-090000"]


def test_rename_writes_the_title_atomically_and_keeps_other_metadata(sessions: Path, monkeypatch) -> None:
    session = _session(sessions, "20261110-090000", metadata={"duration_ms": 61000})
    replaced: list[tuple[str, str]] = []
    real_replace = os.replace
    monkeypatch.setattr(os, "replace", lambda a, b: (replaced.append((str(a), str(b))), real_replace(a, b))[1])
    assert lib.rename_recording(sessions, "20261110-090000", "  New name  ") == "New name"
    assert len(replaced) == 1
    assert Path(replaced[0][0]).parent == session
    assert replaced[0][1] == str(session / "metadata.json")
    assert [p.name for p in session.iterdir() if p.name.endswith(".tmp")] == []
    assert (session / "metadata.json").stat().st_mode & 0o777 == 0o600
    assert json.loads((session / "metadata.json").read_text()) == {"duration_ms": 61000, "title": "New name"}
    assert lib.library_rows(sessions, "en")[0]["title"] == "New name"


@pytest.mark.parametrize("bad_id", ["../outside", "/etc", "a/b", "", None, ".hidden"])
def test_rename_refuses_a_bad_id(sessions: Path, bad_id) -> None:
    with pytest.raises(lib.InvalidRecordingIdError):
        lib.rename_recording(sessions, bad_id, "Title")


@pytest.mark.parametrize("bad_title", ["", "   ", None, "x" * 121, "line\nbreak"])
def test_rename_refuses_a_bad_title(sessions: Path, bad_title) -> None:
    session = _session(sessions, "20261110-090000", metadata={"title": "Keep"})
    with pytest.raises(lib.InvalidTitleError):
        lib.rename_recording(sessions, "20261110-090000", bad_title)
    assert json.loads((session / "metadata.json").read_text())["title"] == "Keep"


def test_rename_refuses_while_recording(sessions: Path) -> None:
    session = _session(sessions, "20261110-090000")
    (session / ".recording").write_text("")
    with pytest.raises(lib.RecordingBusyError):
        lib.rename_recording(sessions, "20261110-090000", "Title")


def test_rename_never_overwrites_corrupt_or_symlinked_metadata(sessions: Path, tmp_path: Path) -> None:
    corrupt = _session(sessions, "20261110-090000")
    (corrupt / "metadata.json").write_text("{not json")
    with pytest.raises(lib.RecordingLibraryError):
        lib.rename_recording(sessions, "20261110-090000", "Title")
    assert (corrupt / "metadata.json").read_text() == "{not json"

    outside = tmp_path / "meta.json"
    outside.write_text("{}")
    linked = _session(sessions, "20261111-090000")
    (linked / "metadata.json").symlink_to(outside)
    with pytest.raises(lib.RecordingLibraryError):
        lib.rename_recording(sessions, "20261111-090000", "Title")
    assert outside.read_text() == "{}"


def test_rename_ignores_a_symlink_planted_at_the_old_temp_name(sessions: Path, tmp_path: Path) -> None:
    session = _session(sessions, "20261110-090000", metadata={"duration_ms": 1})
    victim = tmp_path / "victim.txt"
    victim.write_text("precious")
    (session / "metadata.json.tmp").symlink_to(victim)
    assert lib.rename_recording(sessions, "20261110-090000", "Title") == "Title"
    assert victim.read_text() == "precious"
    assert json.loads((session / "metadata.json").read_text())["title"] == "Title"


def test_rename_failed_write_leaves_no_temp_file_and_keeps_metadata(sessions: Path, monkeypatch) -> None:
    session = _session(sessions, "20261110-090000", metadata={"title": "Keep"})

    def boom(_fd: int) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(os, "fsync", boom)
    with pytest.raises(OSError, match="disk full"):
        lib.rename_recording(sessions, "20261110-090000", "New")
    assert [p.name for p in session.iterdir() if p.name.endswith(".tmp")] == []
    assert json.loads((session / "metadata.json").read_text())["title"] == "Keep"
