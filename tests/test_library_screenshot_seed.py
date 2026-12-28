"""The screenshot script's invented recordings must load through the library's own readers."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

from oncue.core import first_start, recording_folders, recording_library

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "library_screenshots.py"


@pytest.mark.parametrize("lang", ["en", "nl"])
def test_seeded_recordings_are_complete_library_rows(tmp_path: Path, lang: str) -> None:
    spec = importlib.util.spec_from_file_location("library_screenshots", SCRIPT)
    assert spec and spec.loader
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)

    script.seed(tmp_path, lang)

    sessions = tmp_path / "data" / "sessions"
    rows = recording_library.list_recording_rows(sessions, limit=50)
    assert len(rows) == len(script.RECORDINGS)
    assert all(row["has_summary"] and row["duration_minutes"] for row in rows)
    assert sorted(f["name"] for f in recording_folders.list_folders(sessions)) == sorted(script.FOLDERS[lang])
    assert first_start.is_complete(first_start.read_state(tmp_path / "data" / "first_start.json"))
