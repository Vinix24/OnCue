"""Serialization of full test runs through scripts/with_full_test_lock.py.

These tests spawn the real wrapper as a subprocess (never a reimplementation)
and keep their total runtime well under ten seconds. ``xdist_group`` keeps the
four timing-sensitive tests in one worker under ``--dist loadgroup``.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
WRAPPER = REPO_ROOT / "scripts" / "with_full_test_lock.py"
EXPORT_SCRIPT = REPO_ROOT / "scripts" / "export_public.sh"

pytestmark = pytest.mark.xdist_group(name="full-test-lock")


def _env(tmp_path: Path) -> tuple[dict[str, str], Path]:
    """Return an env pointing the wrapper at a lock file in a not-yet-existing dir."""
    lock = tmp_path / "nested" / "full-test.lock"
    env = os.environ.copy()
    env["ONCUE_FULL_TEST_LOCK"] = str(lock)
    return env, lock


def _start(env: dict[str, str], *command: str) -> subprocess.Popen[str]:
    return subprocess.Popen(
        [sys.executable, str(WRAPPER), "--", *command],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


def _wait_for_holder(lock: Path, timeout: float = 5.0) -> dict:
    """Wait until the holder has published its pid/cwd/start time."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            info = json.loads(lock.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError):
            info = None
        if isinstance(info, dict) and info.get("pid"):
            return info
        time.sleep(0.02)
    raise AssertionError(f"holder never recorded itself in {lock}")


def _stop(proc: subprocess.Popen[str]) -> None:
    if proc.poll() is None:
        proc.kill()
    proc.communicate(timeout=5)


def test_second_run_waits_for_the_first_and_then_runs(tmp_path: Path) -> None:
    env, lock = _env(tmp_path)
    marker = tmp_path / "second-ran"
    holder = _start(env, sys.executable, "-c", "import time; time.sleep(2.0)")
    try:
        holder_info = _wait_for_holder(lock)
        waiter = _start(
            env,
            sys.executable,
            "-c",
            f"import pathlib; pathlib.Path({str(marker)!r}).write_text('ran')",
        )
        time.sleep(0.3)
        assert waiter.poll() is None, "second run did not wait for the first"
        assert not marker.exists(), "second run started while the first held the lock"

        _out, err = waiter.communicate(timeout=8)
        assert waiter.returncode == 0, err
        assert marker.read_text(encoding="utf-8") == "ran"
        # The one waiting line names both the lock file and the holder.
        waiting = next(line for line in err.splitlines() if "waiting for" in line)
        assert str(lock) in waiting
        assert f"pid {holder_info['pid']}" in waiting
    finally:
        _stop(holder)


def test_lock_is_released_when_the_holder_is_killed(tmp_path: Path) -> None:
    env, lock = _env(tmp_path)
    holder = _start(env, sys.executable, "-c", "import time; time.sleep(60)")
    try:
        _wait_for_holder(lock)
        holder.kill()
        holder.communicate(timeout=5)
        assert holder.returncode != 0

        marker = tmp_path / "after-kill"
        second = _start(
            env,
            sys.executable,
            "-c",
            f"import pathlib; pathlib.Path({str(marker)!r}).write_text('ran')",
        )
        _out, err = second.communicate(timeout=8)
        assert second.returncode == 0, err
        assert marker.read_text(encoding="utf-8") == "ran"
    finally:
        _stop(holder)


def test_exit_code_passes_through(tmp_path: Path) -> None:
    env, _lock = _env(tmp_path)
    proc = _start(env, sys.executable, "-c", "raise SystemExit(7)")
    _out, err = proc.communicate(timeout=8)
    assert proc.returncode == 7, err


@pytest.mark.skipif(
    not EXPORT_SCRIPT.is_file(),
    reason=(
        "scripts/export_public.sh is itself a SUB_EXCLUDE of the public export, "
        "while this test file is exported; the allowlist check only applies in "
        "the private repo"
    ),
)
def test_wrapper_is_on_the_public_export_allowlist() -> None:
    """ci.yml calls the wrapper in the public repo; a missing file exits 127."""
    text = EXPORT_SCRIPT.read_text(encoding="utf-8")
    allowlist = text[text.index("PUBLIC_PATHS=(") : text.index("GLOB_EXCLUDE_DIRS=(")]
    assert '"scripts/with_full_test_lock.py"' in allowlist
