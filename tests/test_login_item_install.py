"""The login item of the one server and the retirement of the old one (plan 2.1, 3.3 point 1).

Runs the real shell functions with a temporary HOME and a launchctl stub on PATH; the
real launchctl is never called and the real ~/Library is never written.
"""

from __future__ import annotations

import json
import os
import plistlib
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
NEW_LABEL = "nl.vincentvandeth.oncue"
OLD_LABEL = "nl.vnx.sales-copilot"


@pytest.fixture
def env(tmp_path: Path) -> dict[str, object]:
    home = tmp_path / "home"
    (home / "Library/LaunchAgents").mkdir(parents=True)
    stub_dir = tmp_path / "bin"
    stub_dir.mkdir()
    log = tmp_path / "launchctl.log"
    stub = stub_dir / "launchctl"
    stub.write_text(f'#!/bin/bash\necho "$@" >> "{log}"\nexit 0\n')
    stub.chmod(0o755)
    return {"home": home, "stub_dir": stub_dir, "log": log, "tmp": tmp_path}


def _run(env: dict[str, object], snippet: str) -> subprocess.CompletedProcess[str]:
    # first-run.sh sets ROOT_DIR to the checkout; point it at a temporary tree so the
    # run files of the checkout that runs the tests are never touched.
    tree = env["tmp"] / "root"
    tree.mkdir(exist_ok=True)
    return subprocess.run(
        ["/bin/bash", "-c", f'source {ROOT}/scripts/first-run.sh; ROOT_DIR="{tree}"; {snippet}'],
        env={
            "HOME": str(env["home"]),
            "PATH": f"{env['stub_dir']}:/usr/bin:/bin",
        },
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def test_new_plist_has_label_program_run_at_load_and_no_keepalive(env) -> None:
    result = _run(env, "ask_launchd_agent < <(echo y)")
    assert result.returncode == 0, result.stderr

    plist_path = env["home"] / "Library/LaunchAgents" / f"{NEW_LABEL}.plist"
    plist = plistlib.loads(plist_path.read_bytes())
    assert plist["Label"] == NEW_LABEL
    assert plist["ProgramArguments"] == [
        str(env["tmp"] / "root/.venv/bin/python"),
        "-m",
        "oncue",
        "--login",
    ]
    assert plist["RunAtLoad"] is True
    assert plist["KeepAlive"] is False
    assert plist["WorkingDirectory"] == str(env["tmp"] / "root")
    assert "ProcessType" not in plist

    calls = env["log"].read_text().splitlines()
    assert any(c.startswith("bootstrap gui/") and str(plist_path) in c for c in calls)


@pytest.mark.skipif(shutil.which("plutil") is None, reason="plutil is macOS only")
def test_generated_plist_passes_plutil_lint(env) -> None:
    assert _run(env, "ask_launchd_agent < <(echo y)").returncode == 0
    plist_path = env["home"] / "Library/LaunchAgents" / f"{NEW_LABEL}.plist"
    lint = subprocess.run(["plutil", "-lint", str(plist_path)], capture_output=True, text=True, check=False)
    assert lint.returncode == 0, lint.stdout + lint.stderr


def test_old_label_booted_out_and_old_plist_removed(env) -> None:
    old_plist = env["home"] / "Library/LaunchAgents" / f"{OLD_LABEL}.plist"
    old_plist.write_bytes(plistlib.dumps({"Label": OLD_LABEL}))

    result = _run(env, "ask_launchd_agent < <(echo y)")
    assert result.returncode == 0, result.stderr

    assert not old_plist.exists()
    calls = env["log"].read_text().splitlines()
    assert any(c.startswith("bootout gui/") and c.endswith(f"/{OLD_LABEL}") for c in calls)
    assert "Dock" in result.stdout


def test_declining_the_login_item_still_retires_the_old_one(env) -> None:
    old_plist = env["home"] / "Library/LaunchAgents" / f"{OLD_LABEL}.plist"
    old_plist.write_bytes(plistlib.dumps({"Label": OLD_LABEL}))

    result = _run(env, "ask_launchd_agent < <(echo n)")
    assert result.returncode == 0, result.stderr

    # An explicit "n" retires the old item without carrying it over.
    assert list((env["home"] / "Library/LaunchAgents").iterdir()) == []


def test_interactive_yes_with_old_plist_ends_with_exactly_the_new_one(env) -> None:
    old_plist = env["home"] / "Library/LaunchAgents" / f"{OLD_LABEL}.plist"
    old_plist.write_bytes(plistlib.dumps({"Label": OLD_LABEL}))

    result = _run(env, "ask_launchd_agent < <(echo y)")
    assert result.returncode == 0, result.stderr

    names = sorted(p.name for p in (env["home"] / "Library/LaunchAgents").iterdir())
    assert names == [f"{NEW_LABEL}.plist"]


def test_failed_bootstrap_during_carry_over_is_a_warning(env) -> None:
    old_plist = env["home"] / "Library/LaunchAgents" / f"{OLD_LABEL}.plist"
    old_plist.write_bytes(plistlib.dumps({"Label": OLD_LABEL}))
    stub = env["stub_dir"] / "launchctl"
    stub.write_text(f'#!/bin/bash\necho "$@" >> "{env["log"]}"\n[ "$1" = bootstrap ] && exit 1\nexit 0\n')

    result = _run(env, "set -e; retire_old_install; echo finished")
    assert result.returncode == 0, result.stderr
    assert "finished" in result.stdout
    assert "Warning" in result.stderr
    names = sorted(p.name for p in (env["home"] / "Library/LaunchAgents").iterdir())
    assert names == [f"{NEW_LABEL}.plist"]


def test_no_old_plist_and_no_yes_writes_no_login_item(env) -> None:
    result = _run(env, "ask_launchd_agent < <(echo n)")
    assert result.returncode == 0, result.stderr
    assert list((env["home"] / "Library/LaunchAgents").iterdir()) == []


def test_yes_flag_with_old_plist_ends_with_exactly_the_new_one(env) -> None:
    old_plist = env["home"] / "Library/LaunchAgents" / f"{OLD_LABEL}.plist"
    old_plist.write_bytes(plistlib.dumps({"Label": OLD_LABEL}))

    result = _run(env, "AUTO_YES=true; ask_launchd_agent")
    assert result.returncode == 0, result.stderr

    names = sorted(p.name for p in (env["home"] / "Library/LaunchAgents").iterdir())
    assert names == [f"{NEW_LABEL}.plist"]
    calls = env["log"].read_text().splitlines()
    assert any(c.startswith("bootstrap gui/") for c in calls)


def test_retire_keeps_a_run_file_whose_pid_lives_and_removes_a_dead_one(env) -> None:
    tree = env["tmp"] / "tree"
    (tree / "data/run").mkdir(parents=True)
    dead = subprocess.Popen(["/usr/bin/true"])
    dead.wait()
    (tree / "data/run/notetaker.json").write_text(json.dumps({"pid": os.getpid(), "port": 1}))
    (tree / "data/run/copilot.json").write_text(json.dumps({"pid": dead.pid, "port": 1}))

    result = _run(env, f'ROOT_DIR="{tree}"; retire_old_install "{env["tmp"] / "apps"}"')
    assert result.returncode == 0, result.stderr

    assert (tree / "data/run/notetaker.json").exists()
    assert not (tree / "data/run/copilot.json").exists()


@pytest.mark.parametrize("content", ["", "not json", '{"port": 1}', '{"pid": null}'])
def test_retire_keeps_a_run_file_without_a_readable_pid(env, content: str) -> None:
    tree = env["tmp"] / "tree"
    (tree / "data/run").mkdir(parents=True)
    (tree / "data/run/notetaker.json").write_text(content)

    result = _run(env, f'ROOT_DIR="{tree}"; retire_old_install "{env["tmp"] / "apps"}"')
    assert result.returncode == 0, result.stderr
    assert (tree / "data/run/notetaker.json").exists()


def test_retire_removes_old_run_files_and_old_bundle_only(env) -> None:
    tree = env["tmp"] / "tree"
    (tree / "data/run").mkdir(parents=True)
    for name in ("notetaker.json", "copilot.json", "one-server.lock"):
        (tree / "data/run" / name).write_text('{"pid": 999999999, "port": 1}')
    apps = env["tmp"] / "apps"
    (apps / "Start Sales Copilot.app/Contents").mkdir(parents=True)
    (apps / "OnCue.app/Contents").mkdir(parents=True)

    result = _run(env, f'ROOT_DIR="{tree}"; retire_old_install "{apps}"')
    assert result.returncode == 0, result.stderr

    assert not (tree / "data/run/notetaker.json").exists()
    assert not (tree / "data/run/copilot.json").exists()
    assert (tree / "data/run/one-server.lock").exists()
    assert not (apps / "Start Sales Copilot.app").exists()
    assert (apps / "OnCue.app").exists()


def test_retire_is_silent_when_nothing_is_old(env) -> None:
    tree = env["tmp"] / "empty-tree"
    tree.mkdir()
    result = _run(env, f'ROOT_DIR="{tree}"; retire_old_install "{env["tmp"] / "apps"}"')
    assert result.returncode == 0, result.stderr
    assert result.stdout == ""


def _agents(env) -> Path:
    return env["home"] / "Library/LaunchAgents"


def test_explicit_no_removes_an_existing_new_item_and_boots_it_out(env) -> None:
    (_agents(env) / f"{NEW_LABEL}.plist").write_bytes(plistlib.dumps({"Label": NEW_LABEL}))

    result = _run(env, "ask_launchd_agent < <(echo n)")
    assert result.returncode == 0, result.stderr

    assert list(_agents(env).iterdir()) == []
    calls = env["log"].read_text().splitlines()
    assert any(c.startswith("bootout gui/") and c.endswith(f"/{NEW_LABEL}") for c in calls)


def test_enter_alone_also_removes_an_existing_new_item(env) -> None:
    (_agents(env) / f"{NEW_LABEL}.plist").write_bytes(plistlib.dumps({"Label": NEW_LABEL}))

    result = _run(env, "ask_launchd_agent < <(echo)")
    assert result.returncode == 0, result.stderr
    assert list(_agents(env).iterdir()) == []


def test_yes_with_old_plist_bootstraps_exactly_once(env) -> None:
    (_agents(env) / f"{OLD_LABEL}.plist").write_bytes(plistlib.dumps({"Label": OLD_LABEL}))

    result = _run(env, "ask_launchd_agent < <(echo y)")
    assert result.returncode == 0, result.stderr

    calls = env["log"].read_text().splitlines()
    assert len([c for c in calls if c.startswith("bootstrap ")]) == 1
    assert len([c for c in calls if c.startswith("bootout ") and c.endswith(f"/{NEW_LABEL}")]) == 1
    assert [p.name for p in _agents(env).iterdir()] == [f"{NEW_LABEL}.plist"]


def test_yes_flag_carry_over_says_moved_and_not_skipped(env) -> None:
    (_agents(env) / f"{OLD_LABEL}.plist").write_bytes(plistlib.dumps({"Label": OLD_LABEL}))

    result = _run(env, "AUTO_YES=true; ask_launchd_agent")
    assert result.returncode == 0, result.stderr
    assert "Moved the old OnCue login item" in result.stdout
    assert "Removed the old OnCue login item" not in result.stdout
    assert "Skipped" not in result.stdout


def test_yes_flag_without_any_item_still_says_skipped(env) -> None:
    result = _run(env, "AUTO_YES=true; ask_launchd_agent")
    assert result.returncode == 0, result.stderr
    assert "Skipped launchd autostart" in result.stdout


def test_typed_yes_keeps_an_existing_new_item_and_does_not_say_skipped(env) -> None:
    (_agents(env) / f"{NEW_LABEL}.plist").write_bytes(plistlib.dumps({"Label": NEW_LABEL}))

    result = _run(env, "ask_launchd_agent < <(echo Yes)")
    assert result.returncode == 0, result.stderr

    assert [p.name for p in _agents(env).iterdir()] == [f"{NEW_LABEL}.plist"]
    assert "Skipped" not in result.stdout


def _login_item(module: str) -> bytes:
    return plistlib.dumps({"Label": NEW_LABEL, "ProgramArguments": ["/x/python", "-m", module, "--login"]})


def test_new_label_item_with_the_old_module_is_rewritten_and_reloaded(env) -> None:
    plist_path = _agents(env) / f"{NEW_LABEL}.plist"
    plist_path.write_bytes(_login_item("sales_copilot"))

    result = _run(env, "retire_old_install")
    assert result.returncode == 0, result.stderr

    plist = plistlib.loads(plist_path.read_bytes())
    assert plist["ProgramArguments"][1:] == ["-m", "oncue", "--login"]
    calls = env["log"].read_text().splitlines()
    assert any(c.startswith("bootout gui/") and c.endswith(f"/{NEW_LABEL}") for c in calls)
    assert any(c.startswith("bootstrap gui/") and str(plist_path) in c for c in calls)


def test_new_label_item_that_already_says_oncue_is_left_byte_identical(env) -> None:
    plist_path = _agents(env) / f"{NEW_LABEL}.plist"
    before = _login_item("oncue")
    plist_path.write_bytes(before)

    result = _run(env, "retire_old_install")
    assert result.returncode == 0, result.stderr

    assert plist_path.read_bytes() == before
    assert not any(c.startswith("bootstrap ") for c in env["log"].read_text().splitlines())
