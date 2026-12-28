"""The cross-platform file lock and the instance lock built on it; runs on macOS, Linux and Windows."""

from __future__ import annotations

import os

import pytest

from oncue.core import app_speed_check
from oncue.core.file_lock import LockHeldError, try_lock_exclusive
from oncue.server.instance_lock import AnotherServerRunningError, take_instance_lock


def test_second_handle_cannot_lock_until_first_closes(tmp_path):
    path = tmp_path / "x.lock"
    first = open(path, "a+")
    second = open(path, "a+")
    try:
        try_lock_exclusive(first)
        with pytest.raises(LockHeldError):
            try_lock_exclusive(second)
        first.close()
        try_lock_exclusive(second)
    finally:
        first.close()
        second.close()


def test_lock_accepts_a_raw_descriptor(tmp_path):
    path = tmp_path / "fd.lock"
    fd1 = os.open(path, os.O_CREAT | os.O_RDWR)
    fd2 = os.open(path, os.O_CREAT | os.O_RDWR)
    try:
        try_lock_exclusive(fd1)
        with pytest.raises(LockHeldError):
            try_lock_exclusive(fd2)
    finally:
        os.close(fd1)
        os.close(fd2)


def test_a_failure_that_is_not_a_held_lock_stays_visible(tmp_path):
    handle = open(tmp_path / "closed.lock", "a+")
    handle.close()
    with pytest.raises(ValueError):
        try_lock_exclusive(handle)  # closed file: fileno() fails, never read as "free"


def test_take_instance_lock_refuses_a_second_server_then_succeeds_after_close(tmp_path):
    first = take_instance_lock(tmp_path)
    try:
        with pytest.raises(AnotherServerRunningError, match="already running"):
            take_instance_lock(tmp_path)
    finally:
        first.close()
    take_instance_lock(tmp_path).close()


def test_speed_check_claim_is_none_while_another_launch_holds_it(tmp_path):
    state = tmp_path / "speed.json"
    fd = app_speed_check._claim_lock(state)
    assert fd is not None
    try:
        assert app_speed_check._claim_lock(state) is None
    finally:
        os.close(fd)
    again = app_speed_check._claim_lock(state)
    assert again is not None
    os.close(again)
