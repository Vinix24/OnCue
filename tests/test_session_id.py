"""One collision-safe recording id (plan een-server 1.7): format, exclusive folder, old ids."""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import os
from pathlib import Path

import pytest

from oncue.audio import recorder_engine
from oncue.audio.recorder_engine import RecorderEngine
from oncue.core import recording_library as lib
from oncue.notetaker.sessions import session_header_facts
from oncue.server.recording import RecordingController
from oncue.server.state import AppState
from oncue.server.transcription import TranscriptionQueue
from tests.test_recorder_engine import FakeStream

UUID = "0b5e1c3a-9f2d-4c1e-8a7b-6d5e4f3a2b1c"
TAKEN = "20261122-142530-aaaaaa"


def _engine(out_dir: Path) -> RecorderEngine:
    return RecorderEngine(out_dir=out_dir, streams={"prospect": FakeStream([]), "self": FakeStream([])})


def _taken(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ids: list[str]) -> list[str]:
    """TAKEN exists already; the engine draws ``ids`` in turn (the last one repeats)."""
    (tmp_path / TAKEN).mkdir()
    drawn: list[str] = []

    def draw() -> str:
        drawn.append(ids[min(len(drawn), len(ids) - 1)])
        return drawn[-1]

    monkeypatch.setattr(recorder_engine, "new_session_id", draw)
    return drawn


def test_the_id_is_a_timestamp_and_six_base32_characters() -> None:
    session_id = lib.new_session_id(dt.datetime(2026, 11, 22, 14, 25, 30))
    assert session_id.startswith("20261122-142530-") and len(session_id) == 22
    assert all(
        lib.NOTETAKER_ID_RE.fullmatch(i)
        for i in [session_id, "20261122-142530"] + [lib.new_session_id() for _ in range(50)]
    )
    for other in (UUID, "20261122-142530-K3M9QZ", "20261122-142530-k3m7q1", "20261122-142530-k3m7qzz"):
        assert not lib.NOTETAKER_ID_RE.fullmatch(other)


def test_a_collision_draws_a_new_suffix(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    drawn = _taken(tmp_path, monkeypatch, [TAKEN, "20261122-142530-bbbbbb"])
    (tmp_path / TAKEN / "keep.txt").write_text("the other recording")
    engine = _engine(tmp_path)
    directory = engine.start(run_loop=False)
    engine.stop()
    assert drawn == [TAKEN, "20261122-142530-bbbbbb"] and directory.name == "20261122-142530-bbbbbb"
    assert sorted(p.name for p in (tmp_path / TAKEN).iterdir()) == ["keep.txt"]  # not merged
    assert (directory.stat().st_mode & 0o777) == 0o700


def test_five_collisions_start_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    drawn = _taken(tmp_path, monkeypatch, [TAKEN])
    state = AppState()
    controller = RecordingController(state, TranscriptionQueue(state, lambda _loop: None), lambda: asyncio.sleep(0))
    result = asyncio.run(controller.start(lambda _source: _engine(tmp_path)))
    assert (result.ok, result.status, result.reason, len(drawn)) == (False, "failed", "session_id_exhausted", 5)
    assert state.recording.engine is None and state.recording.starting is False
    assert [p.name for p in tmp_path.iterdir()] == [TAKEN]


def test_session_started_at_reads_the_name_then_metadata_then_mtime(tmp_path: Path) -> None:
    new, old, with_meta, bare = (
        tmp_path / n
        for n in ("20261122-142530-k3m7qz", "20261122-142530", UUID, "a1b2c3d4-0000-0000-0000-000000000000")
    )
    for folder in (new, old, with_meta, bare):
        folder.mkdir()
    (with_meta / "metadata.json").write_text(json.dumps({"started_at": "2026-11-20T09:15:00+00:00"}))
    os.utime(bare, (dt.datetime(2026, 1, 2, 3, 4).timestamp(),) * 2)
    assert lib.session_started_at(new) == lib.session_started_at(old) == dt.datetime(2026, 11, 22, 14, 25, 30)
    expected = dt.datetime(2026, 11, 20, 9, 15, tzinfo=dt.UTC).astimezone().replace(tzinfo=None)
    assert lib.session_started_at(with_meta) == expected
    assert lib.session_started_at(bare) == dt.datetime(2026, 1, 2, 3, 4)
    assert session_header_facts(new)[:2] == ("2026-11-22", "14:25")


def test_old_uuid_and_timestamp_folders_still_resolve(tmp_path: Path) -> None:
    for name in (UUID, "20261120-091500", "20261122-142530-k3m7qz"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "transcript.md").write_text("[00:01] Me: hello\n")
    (tmp_path / UUID / "metadata.json").write_text(json.dumps({"started_at": "2026-11-01T08:00:00+00:00"}))
    assert lib.resolve_session_dir(UUID, tmp_path) == (tmp_path / UUID).resolve()
    rows = {row["id"]: row["deletable"] for row in lib.library_rows(tmp_path, "en")}
    assert rows == {UUID: True, "20261120-091500": True, "20261122-142530-k3m7qz": True}
