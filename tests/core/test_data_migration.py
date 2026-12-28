"""The ``SalesCopilot`` data folder moves to OnCue on first use, against real files in a fake HOME."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from oncue.core import paths

fcntl = pytest.importorskip("fcntl")

ENV = "# licence\nSALES_COPILOT_LICENSE=SCP-key-1234\nLLM_PROVIDER=ollama\nSALES_COPILOT_DEV_TIER=free  # tier\n"
RENAMED = "# licence\nONCUE_LICENSE=SCP-key-1234\nLLM_PROVIDER=ollama\nONCUE_DEV_TIER=free  # tier\n"


@pytest.fixture
def home(tmp_path, monkeypatch) -> Path:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(paths, "is_frozen_app", lambda: True)
    monkeypatch.setattr(paths, "_chosen", {})
    monkeypatch.setattr(paths, "_pins", [])
    support = tmp_path / "Library" / "Application Support"
    support.mkdir(parents=True)
    yield support
    for fd in paths._pins:
        os.close(fd)


def _v1_layout(support: Path) -> Path:
    old = support / "SalesCopilot"
    files = {
        "data/sessions/20261101-101010/mic.wav": b"RIFF\x24\x00\x00\x00WAVEfmt ",
        "data/sessions/20261101-101010/session.json": b'{"id": "20261101-101010"}',
        "data/reports/20261101-101010.json": b'{"summary": "x"}',
        "models/ggml-large-v3-turbo.bin": os.urandom(4096),
        ".env": ENV.encode(),
    }
    for rel, data in files.items():
        path = old / rel
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        path.write_bytes(data)
        path.chmod(0o600)
    for folder in [old, *old.rglob("*")]:
        if folder.is_dir():
            folder.chmod(0o700)
    return old


def _tree(root: Path) -> dict[str, tuple[str, int]]:
    def digest(p: Path) -> str:
        return hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else ""

    return {str(p.relative_to(root)): (digest(p), p.stat().st_mode & 0o777) for p in root.rglob("*")}


def test_first_start_moves_everything_and_renames_settings(home):
    old = _v1_layout(home)
    before = _tree(old)
    assert paths.resolve_app_support() == home / "OnCue"
    assert not old.exists()
    after = _tree(home / "OnCue")
    assert after.pop(".env")[1] == 0o600
    before.pop(".env")
    assert after.pop("run/in-use.lock")[1] == 0o600 and after.pop("run")[1] == 0o700  # pinned
    assert after == before  # byte-identical, 0700 folders and 0600 files kept
    assert (home / "OnCue" / ".env").read_text() == RENAMED
    assert (home / ".oncue-move.lock").stat().st_mode & 0o777 == 0o600


def test_two_processes_at_once_both_end_on_oncue(home):
    old = _v1_layout(home)
    code = "import sys; from pathlib import Path; from oncue.core import paths as p"
    code += "; print(p._data_dir_in(Path(sys.argv[1])))"
    procs = [subprocess.Popen([sys.executable, "-c", code, str(home)], stdout=subprocess.PIPE, text=True) for _ in "ab"]
    assert {p.communicate(timeout=60)[0].strip() for p in procs} == {str(home / "OnCue")}
    assert not old.exists() and (home / "OnCue" / ".env").read_text() == RENAMED


def test_rename_lost_to_another_process_uses_oncue(home, monkeypatch):
    old, real_rename = _v1_layout(home), os.rename

    def moved_elsewhere(src, dst):
        real_rename(src, dst)
        raise OSError("raced")

    monkeypatch.setattr(os, "rename", moved_elsewhere)
    assert paths.resolve_app_support() == home / "OnCue"
    assert not old.exists() and (home / "OnCue" / ".env").read_text() == RENAMED


def test_failed_env_write_leaves_no_temporary_file(home, monkeypatch):
    _v1_layout(home)
    monkeypatch.setattr(os, "replace", lambda *a: (_ for _ in ()).throw(OSError("disk full")))
    assert paths.resolve_app_support() == home / "OnCue"
    assert sorted(p.name for p in (home / "OnCue").glob(".env*")) == [".env"]
    assert (home / "OnCue" / ".env").read_text() == ENV


@pytest.mark.parametrize("name", ["copilot.json", "notetaker.json"])
def test_live_v1_pid_blocks_the_move_and_a_dead_one_does_not(home, name):
    old = _v1_layout(home)
    (old / "data" / "run").mkdir()
    dead = subprocess.Popen([sys.executable, "-c", ""])
    dead.wait()
    (old / "data" / "run" / name).write_text(json.dumps({"pid": os.getpid(), "port": 8000}))
    assert paths.resolve_app_support() == old
    (old / "data" / "run" / name).write_text(json.dumps({"pid": dead.pid, "port": 8000}))
    paths._chosen.clear()
    os.close(paths._pins.pop())  # this process pinned the old folder; let it go
    assert paths.resolve_app_support() == home / "OnCue"


def test_second_start_is_a_no_op(home):
    _v1_layout(home)
    paths.resolve_app_support()
    moved = _tree(home / "OnCue")
    paths._chosen.clear()
    assert paths.resolve_app_support() == home / "OnCue"
    assert _tree(home / "OnCue") == moved


def test_failing_rename_keeps_the_old_folder_in_use(home, caplog):
    old = _v1_layout(home)
    before = _tree(old)
    (home / ".oncue-move.lock").touch()
    home.chmod(0o500)
    try:
        assert paths.resolve_app_support() == old
    finally:
        home.chmod(0o700)
    pinned = _tree(old)
    assert pinned.pop("run/in-use.lock")[1] == 0o600 and pinned.pop("run")[1] == 0o700
    assert pinned == before
    assert not (home / "OnCue").exists()
    assert "could not move" in caplog.text


def test_empty_oncue_is_set_aside_and_the_old_folder_moves(home):
    old = _v1_layout(home)
    before = _tree(old)
    (home / "OnCue" / "data" / "sessions").mkdir(parents=True)
    (home / "OnCue" / "keep.txt").write_text("test build")
    assert paths.resolve_app_support() == home / "OnCue"
    assert not old.exists()
    [aside] = home.glob("OnCue.unused-*")
    assert re.fullmatch(r"OnCue\.unused-\d{8}T\d{6}Z", aside.name)
    assert (aside / "keep.txt").read_text() == "test build"
    assert _tree(home / "OnCue").keys() - {"run", "run/in-use.lock"} == before.keys()


def test_both_folders_present_nothing_moves(home, caplog):
    old = _v1_layout(home)
    before = _tree(old)
    (home / "OnCue" / "data" / "sessions" / "20261120-090000").mkdir(parents=True)
    (home / "OnCue" / "keep.txt").write_text("new")
    assert paths.resolve_app_support() == home / "OnCue"
    assert _tree(old) == before
    assert (home / "OnCue" / "keep.txt").read_text() == "new"
    assert str(old) in caplog.text and str(home / "OnCue") in caplog.text


@pytest.mark.parametrize("lock", ["run/shell.lock", "data/run/one-server.lock"])
def test_held_old_lock_blocks_the_move(home, lock):
    old = _v1_layout(home)
    (old / lock).parent.mkdir(parents=True, exist_ok=True)
    with open(old / lock, "w") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        assert paths.resolve_app_support() == old
    assert not (home / "OnCue").exists()
    assert (old / ".env").read_text() == ENV


def test_held_in_use_pin_blocks_the_move_and_a_decision_for_old_pins_it(home):
    old = _v1_layout(home)
    (old / "run").mkdir()
    with open(old / "run" / "in-use.lock", "w") as held:
        fcntl.flock(held, fcntl.LOCK_SH)
        assert paths.resolve_app_support() == old
    assert not (home / "OnCue").exists()
    with open(old / "run" / "in-use.lock") as probe:  # this process now pins the old folder itself
        with pytest.raises(BlockingIOError):
            fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)


def test_overflowing_pid_counts_as_in_use(home):
    old = _v1_layout(home)
    (old / "data" / "run").mkdir()
    (old / "data" / "run" / "copilot.json").write_text('{"pid": 99999999999999999999}')
    assert paths.resolve_app_support() == old


def test_failing_move_lock_flock_decides_without_moving(home, monkeypatch, caplog):
    old = _v1_layout(home)
    real = fcntl.flock

    def flock(fd, op):
        if op == fcntl.LOCK_EX:
            raise OSError(45, "Operation not supported")
        return real(fd, op)

    monkeypatch.setattr(paths.fcntl, "flock", flock)
    assert paths.resolve_app_support() == old
    assert old.exists() and not (home / "OnCue").exists()
    assert "cannot lock" in caplog.text


def test_a_process_on_an_empty_oncue_pins_it_against_a_later_set_aside(home):
    (home / "OnCue").mkdir()
    assert paths.resolve_app_support() == home / "OnCue"
    old = _v1_layout(home)  # a v1.0.0 recreates the old folder while this process uses OnCue
    paths._chosen.clear()
    assert paths.resolve_app_support() == home / "OnCue"
    assert old.exists() and not list(home.glob("OnCue.unused-*"))


def test_spare_oncue_next_to_an_old_folder_in_use_uses_the_old_folder(home):
    old = _v1_layout(home)
    (home / "OnCue").mkdir()
    (old / "run").mkdir()
    with open(old / "run" / "shell.lock", "w") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        assert paths.resolve_app_support() == old
    assert _tree(home / "OnCue") == {} and not list(home.glob("OnCue.unused-*"))


def test_an_oncue_with_only_a_ds_store_counts_as_empty(home):
    old = _v1_layout(home)
    (home / "OnCue" / "data" / "sessions").mkdir(parents=True)
    (home / "OnCue" / "data" / "sessions" / ".DS_Store").write_bytes(b"\0")
    assert paths.resolve_app_support() == home / "OnCue"
    assert not old.exists() and len(list(home.glob("OnCue.unused-*"))) == 1
