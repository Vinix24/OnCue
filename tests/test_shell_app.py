"""Exercise assembly with real Mach-O executables, without launching an app."""

import os
import plistlib
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

import setup_app

ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.skipif(sys.platform != "darwin", reason="Mach-O packaging")


@pytest.fixture()
def pieces(tmp_path):
    app = tmp_path / "OnCue.app"
    main = app / "Contents/MacOS/OnCue"
    main.parent.mkdir(parents=True)
    shutil.copy("/usr/bin/true", main)
    shell = tmp_path / "shell"
    shutil.copy("/usr/bin/false", shell)
    (app / "Contents/Info.plist").write_bytes(plistlib.dumps(setup_app.info_plist("old")))
    return app, main, shell


def assemble(app, shell):
    return subprocess.run(
        [sys.executable, str(ROOT / "scripts/assemble_shell_app.py"), str(app), str(shell)],
        capture_output=True,
        text=True,
    )


def test_assembly_preserves_runtime_stamps_atomically_and_rejects_repeat(pieces):
    app, main, shell = pieces
    original = main.read_bytes()
    plist = app / "Contents/Info.plist"
    inode = plist.stat().st_ino
    nested = app / "Contents/Helpers/OnCue Bar.app"
    nested.mkdir(parents=True)
    result = assemble(app, shell)
    assert result.returncode == 0, result.stderr
    assert main.read_bytes() == shell.read_bytes()
    assert main.with_name("OnCue-runtime").read_bytes() == original
    assert all(os.access(path, os.X_OK) for path in (main, main.with_name("OnCue-runtime")))
    info = plistlib.loads(plist.read_bytes())
    assert info["CFBundleExecutable"] == "OnCue" and info["LSMultipleInstancesProhibited"] is True
    assert info["LSMinimumSystemVersion"] == "15.0" and info["NSPrincipalClass"] == "NSApplication"
    assert info["LSApplicationCategoryType"] == "public.app-category.business"
    assert "ONCUE_SHELL_MODE" not in info.get("LSEnvironment", {})
    assert info["NSMicrophoneUsageDescription"] and info["NSAudioCaptureUsageDescription"]
    version = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]
    assert info["CFBundleVersion"] == info["CFBundleShortVersionString"] == version
    assert plist.stat().st_ino != inode and not list(app.rglob("*.tmp")) and not nested.exists()
    assert "already has OnCue-runtime" in assemble(app, shell).stderr
    nested.mkdir()
    gate = subprocess.run(
        [sys.executable, str(ROOT / "scripts/check_bundle_gate.py"), str(app), "--deep-lane-only"],
        capture_output=True,
        text=True,
    )
    assert gate.returncode == 1 and "OnCue Bar.app" in gate.stderr


@pytest.mark.parametrize("bad", ["runtime", "shell", "malformed", "mode", "plist", "symlink"])
def test_assembly_refuses_invalid_pieces_before_moving_runtime(pieces, bad):
    app, main, shell = pieces
    if bad in ("runtime", "shell"):
        (main if bad == "runtime" else shell).rename(shell.with_name("absent"))
    elif bad == "malformed":
        shell.write_bytes(b"not Mach-O")
    elif bad == "mode":
        shell.chmod(0o644)
    elif bad == "plist":
        (app / "Contents/Info.plist").write_bytes(b"not a plist")
    else:
        nested = app / "Contents/Helpers/OnCue Bar.app"
        nested.parent.mkdir()
        nested.symlink_to(shell.parent, target_is_directory=True)
    assert assemble(app, shell).returncode != 0
    assert not main.with_name("OnCue-runtime").exists()


@pytest.fixture(scope="session")
def built_shell(tmp_path_factory):
    if sys.platform != "darwin":
        pytest.skip("shell builds on macOS")
    result = subprocess.run(
        ["bash", str(ROOT / "scripts/build_oncue_shell.sh"), str(tmp_path_factory.mktemp("shell"))],
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert result.returncode == 0, result.stderr
    return Path(result.stdout.strip())


def test_assembled_shell_signs_adhoc_and_reports_version(pieces, built_shell):
    app, main, _shell = pieces
    assert assemble(app, built_shell).returncode == 0
    signed = subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts/sign_app.py"),
            "app",
            str(app),
            "--identity",
            "-",
            "--entitlements",
            str(ROOT / "scripts/oncue.entitlements"),
        ],
        capture_output=True,
        text=True,
    )
    assert signed.returncode == 0, signed.stderr
    for executable in (main, main.with_name("OnCue-runtime")):
        ent = subprocess.run(["codesign", "-d", "--entitlements", ":-", str(executable)], capture_output=True)
        assert ent.returncode == 0, ent.stderr
        values = plistlib.loads(ent.stdout)
        assert values["com.apple.security.device.audio-input"] is True
        assert ("com.apple.security.cs.allow-jit" in values) is (executable != main)
    version = subprocess.run([str(main), "--shell-version"], capture_output=True, text=True)
    assert version.returncode == 0 and version.stdout.strip() == setup_app._read_version()
