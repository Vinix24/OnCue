"""Recording folders persist independently of recording metadata and trash moves."""

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import pytest

from oncue.core import recording_folders as rf
from oncue.core import recording_library as lib
from oncue.core import recording_trash as trash
from tests.test_recording_trash import retention_paths as retention_paths

SID = "20261201-100000"


@pytest.fixture
def sessions(tmp_path):
    base = tmp_path / "sessions"
    entry = base / SID
    entry.mkdir(parents=True)
    (entry / "transcript.md").write_text("[00:01] Me: budget\n")
    return base


def test_create_rename_assign_unassign_and_delete(sessions):
    assert rf.list_folders(sessions) == []
    folder = rf.create_folder(sessions, "  Équipe 東京  ")
    fid = folder["id"]
    assert folder == {"id": fid, "name": "Équipe 東京", "session_count": 0}
    assert rf.rename_folder(sessions, fid, " Revised ")["name"] == "Revised"
    rf.assign_session(sessions, SID, fid)
    assert rf.list_folders(sessions) == [{"id": fid, "name": "Revised", "session_count": 1}]
    assert lib.library_rows(sessions, "en", folder_id=fid)[0]["folder_id"] == fid
    assert lib.library_rows(sessions, "en", folder_id="none") == []
    rf.assign_session(sessions, SID, None)
    assert lib.library_rows(sessions, "en", folder_id="none")[0]["folder_id"] is None
    rf.assign_session(sessions, SID, fid)
    other = rf.create_folder(sessions, "Other")
    rf.assign_session(sessions, SID, other["id"])
    assert rf.folder_assignments(sessions) == {SID: other["id"]}
    rf.delete_folder(sessions, other["id"])
    assert rf.folder_assignments(sessions) == {}
    assert (sessions / SID / "transcript.md").read_text() == "[00:01] Me: budget\n"
    assert not (sessions / ".trash").exists()


@pytest.mark.parametrize("name", [None, 42, "", "  ", "x" * 81, "a/b", "a\\b", "\nx", "x\x7f", "x\x85", "x\u200b"])
def test_invalid_names_never_change_state(sessions, name):
    fid = rf.create_folder(sessions, "Valid")["id"]
    before = (sessions / rf.STATE_NAME).read_bytes()
    for action, args in ((rf.create_folder, (name,)), (rf.rename_folder, (fid, name))):
        with pytest.raises(rf.InvalidFolderError):
            action(sessions, *args)
    assert (sessions / rf.STATE_NAME).read_bytes() == before


def test_unicode_casefold_duplicates_and_length_boundary(sessions):
    fid = rf.create_folder(sessions, "Straße")["id"]
    rf.rename_folder(sessions, fid, "STRASSE")
    with pytest.raises(rf.DuplicateFolderError):
        rf.create_folder(sessions, " strasse ")
    other = rf.create_folder(sessions, "x" * 80)["id"]
    with pytest.raises(rf.DuplicateFolderError):
        rf.rename_folder(sessions, other, "Straße")
    rf.create_folder(sessions, "Café")
    with pytest.raises(rf.DuplicateFolderError):
        rf.create_folder(sessions, "Cafe\u0301")


@pytest.mark.parametrize("bad", [None, 42, "", "..", "../outside", "/absolute", "a/b"])
def test_invalid_ids_are_refused_before_lookup(sessions, bad):
    for action, args in ((rf.rename_folder, (bad, "Name")), (rf.delete_folder, (bad,))):
        with pytest.raises(rf.InvalidFolderError):
            action(sessions, *args)
    with pytest.raises(lib.InvalidRecordingIdError):
        rf.assign_session(sessions, bad, None)


def test_unknown_ids_symlinks_empty_sessions_and_exact_matching(sessions, tmp_path):
    fid = rf.create_folder(sessions, "Folder")["id"]
    for action, args in (
        (rf.rename_folder, ("0" * 32, "Name")), (rf.delete_folder, ("0" * 32,)),
        (rf.assign_session, (SID, "0" * 32)), (rf.folder_assignments, ("0" * 32,)),
    ):
        with pytest.raises(rf.FolderNotFoundError):
            action(sessions, *args)
    (sessions / "empty").mkdir()
    (sessions / "linked").symlink_to(sessions / SID, target_is_directory=True)
    for sid in (SID + "-other", "missing", "empty", "linked"):
        with pytest.raises(lib.RecordingNotFoundError):
            rf.assign_session(sessions, sid, fid)
    assert rf.list_folders(tmp_path / "another" / "sessions") == []
    assert rf.folder_assignments(sessions) == {}


@pytest.mark.parametrize("delete_folder", [False, True])
def test_trash_restore_retains_folder_unless_deleted(sessions, delete_folder):
    fid = rf.create_folder(sessions, "Archive")["id"]
    rf.assign_session(sessions, SID, fid)
    trash.move_to_trash(sessions, SID)
    assert rf.list_folders(sessions)[0]["session_count"] == 0
    assert rf.folder_assignments(sessions)[SID] == fid
    if delete_folder:
        rf.delete_folder(sessions, fid)
    trash.restore_from_trash(sessions, SID)
    assert lib.library_rows(sessions, "en")[0]["folder_id"] == (None if delete_folder else fid)
    if not delete_folder:
        assert rf.list_folders(sessions)[0]["session_count"] == 1


def test_concurrent_read_modify_write_keeps_all_updates(sessions):
    barrier = Barrier(8)

    def create_and_assign(i):
        sid = f"recording-{i}"
        (sessions / sid).mkdir()
        (sessions / sid / "transcript.md").write_text("text")
        barrier.wait(timeout=5)
        fid = rf.create_folder(sessions, f"Folder {i}")["id"]
        rf.assign_session(sessions, sid, fid)
        rf.rename_folder(sessions, fid, f"Renamed {i}")
        return sid, fid

    with ThreadPoolExecutor(max_workers=8) as pool:
        expected = dict(pool.map(create_and_assign, range(8)))
    assert rf.folder_assignments(sessions) == expected
    assert len(rf.list_folders(sessions)) == 8
    assert all(row["session_count"] == 1 for row in rf.list_folders(sessions))


@pytest.mark.parametrize("raw", [
    "{", "null", "[]", '{}',
    '{"version":2,"folders":{},"assignments":{}}',
    '{"version":true,"folders":{},"assignments":{}}',
    '{"version":1,"folders":null,"assignments":{}}',
    '{"version":1,"folders":{},"assignments":{"recording":"missing"}}',
    '{"version":1,"version":1,"folders":{},"assignments":{}}',
    json.dumps({"version": 1, "folders": {"a" * 32: None}, "assignments": {}}),
    json.dumps({"version": 1, "folders": {"a" * 32: " Work "}, "assignments": {}}),
    json.dumps({"version": 1, "folders": {"a" * 32: "Work", "b" * 32: "WORK"}, "assignments": {}}),
    json.dumps({"version": 1, "folders": {"../outside": "Work"}, "assignments": {}}),
    json.dumps({"version": 1, "folders": {"a" * 32: "Work"}, "assignments": {"../x": "a" * 32}}),
    json.dumps({"version": 1, "folders": {"a" * 32: "Work"}, "assignments": {SID: None}}),
])
def test_corrupt_state_never_becomes_empty_or_gets_overwritten(sessions, raw):
    path = sessions / rf.STATE_NAME
    path.write_text(raw)
    for action, args in ((rf.list_folders, ()), (rf.create_folder, ("New",)), (rf.folder_assignments, ())):
        with pytest.raises(rf.FolderStorageError):
            action(sessions, *args)
    assert path.read_text() == raw


def test_symlinked_state_is_refused(sessions, tmp_path):
    outside = tmp_path / "outside.json"
    outside.write_text("{}")
    (sessions / rf.STATE_NAME).symlink_to(outside)
    with pytest.raises(rf.FolderStorageError):
        rf.create_folder(sessions, "New")
    assert outside.read_text() == "{}"


def test_failed_read_and_replace_stay_visible_and_preserve_state(sessions, monkeypatch):
    rf.create_folder(sessions, "Original")
    path = sessions / rf.STATE_NAME
    before = path.read_bytes()

    def fail(*args, **kwargs):
        raise OSError("disk unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(Path, "read_text", fail)
        with pytest.raises(rf.FolderStorageError, match="unreadable"):
            rf.create_folder(sessions, "New")
    with monkeypatch.context() as patch:
        patch.setattr(rf.os, "replace", fail)
        with pytest.raises(OSError, match="disk unavailable"):
            rf.create_folder(sessions, "New")
    assert path.read_bytes() == before
    assert not list(sessions.glob("*.tmp"))
    assert json.loads(before)["version"] == 1


def test_atomic_replace_publishes_complete_state(sessions, monkeypatch):
    fid = rf.create_folder(sessions, "Original")["id"]
    path = sessions / rf.STATE_NAME
    before = path.read_bytes()
    replace = rf.os.replace
    observed = []

    def inspect(source, destination):
        assert Path(source).parent == sessions and str(source).endswith(".tmp")
        assert Path(destination) == path and path.read_bytes() == before
        assert json.loads(Path(source).read_text())["assignments"] == {SID: fid}
        observed.append(True)
        replace(source, destination)

    monkeypatch.setattr(rf.os, "replace", inspect)
    rf.assign_session(sessions, SID, fid)
    assert observed == [True]


def test_concurrent_duplicate_check_and_write_share_the_lock(sessions):
    barrier = Barrier(8)

    def create(i):
        barrier.wait(timeout=5)
        try:
            rf.create_folder(sessions, "WORK" if i % 2 else "Work")
        except rf.DuplicateFolderError:
            return "duplicate"
        return "created"

    with ThreadPoolExecutor(max_workers=8) as pool:
        outcomes = list(pool.map(create, range(8)))
    assert outcomes.count("created") == 1 and outcomes.count("duplicate") == 7
    assert len(rf.list_folders(sessions)) == 1


def test_counts_match_visible_library_including_report_only_sessions(sessions):
    fid = rf.create_folder(sessions, "All")["id"]
    report_only = "3f2b8c1e-9a44-4d1b-8e0a-5c6d7e8f9a0b"
    (sessions / report_only).mkdir()
    reports = sessions.parent / "reports"
    reports.mkdir()
    (reports / f"2026-12-01T10-00-00_{report_only}_report.json").write_text(json.dumps({"session_id": report_only}))
    for sid in (SID, report_only):
        rf.assign_session(sessions, sid, fid)
    assert rf.list_folders(sessions)[0]["session_count"] == len(lib.library_rows(sessions, "en", folder_id=fid)) == 2
    trash.move_to_trash(sessions, SID)
    trash.delete_from_trash(sessions, SID)
    assert rf.list_folders(sessions)[0]["session_count"] == 1
    assert rf.folder_assignments(sessions)[SID] == fid
