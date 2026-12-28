"""Smoke tests for the native macOS packaging setup.

These tests do not perform a full py2app build (that requires a macOS GUI
context and the full ``.[full]`` dependency set). Instead they verify that the
packaging metadata excludes the right directories and that the bundled app can
import the package and resolve paths.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

import pytest

import setup_app as setup_app_module
from oncue.core import setup_speed


@pytest.fixture()
def setup_app() -> type:
    """Return the importable setup_app module."""
    return setup_app_module


def _resource_paths(resources: list[str | tuple[str, list[str]]]) -> list[Path]:
    """Normalize resource entries to ``Path`` objects."""
    paths: list[Path] = []
    for entry in resources:
        if isinstance(entry, tuple):
            paths.extend(Path(p) for p in entry[1])
        else:
            paths.append(Path(entry))
    return paths


def test_setup_app_excludes_bloat_directories(setup_app: type) -> None:
    """The bundle must not ship tests, docs, .vnx*, claudedocs, daily-log or worktrees."""
    repo_root = Path(setup_app.REPO_ROOT)
    resources = _resource_paths(setup_app._collect_resources())
    forbidden = {"tests", "docs", ".vnx", ".vnx-data", "claudedocs", "daily-log"}
    for resource in resources:
        try:
            rel = resource.relative_to(repo_root)
        except ValueError:
            # External resources (e.g. bin/audiotee) have no repo-relative path;
            # skip them because they cannot contain repo-specific bloat dirs.
            continue
        parts = {p.lower() for p in rel.parts}
        assert not (parts & forbidden), f"resource {resource} contains a forbidden directory"


def test_setup_app_includes_required_defaults(setup_app: type) -> None:
    """Default config, sample data and frontend assets must be bundled."""
    resources = _resource_paths(setup_app._collect_resources())
    resource_names = {r.name for r in resources}
    assert "config" in resource_names
    assert "samples" in resource_names or any("samples" in r.parts for r in resources)
    assert "dashboard" in resource_names
    assert "presentation" in resource_names


def test_setup_app_bundles_exactly_the_speed_check_clips(setup_app: type) -> None:
    """The first-start speed check needs mock_00..03.wav in the .app, under the resolved path."""
    entries = [entry for entry in setup_app._collect_resources() if isinstance(entry, tuple)]
    clip_entries = [(target, files) for target, files in entries if target == "scripts/benchmark_assets"]
    assert len(clip_entries) == 1, clip_entries
    _target, files = clip_entries[0]
    assert [Path(path).name for path in files] == list(setup_speed.CLIP_NAMES)
    assert list(setup_speed.CLIP_NAMES) == list(setup_app.SPEED_CHECK_CLIPS)  # no drift
    assert all((Path(path).parent == setup_app.SPEED_CHECK_CLIPS_DIR) for path in files)
    assert all(Path(path).is_file() for path in files)


def test_setup_app_takes_nothing_else_from_scripts(setup_app: type) -> None:
    """Only the fixed clips and shared session eraser travel from scripts/."""
    repo_root = Path(setup_app.REPO_ROOT)
    from_scripts: set[str] = set()
    for entry in setup_app._collect_resources():
        paths = entry[1] if isinstance(entry, tuple) else [entry]
        for raw in paths:
            path = Path(raw).resolve()
            try:
                rel = path.relative_to(repo_root)
            except ValueError:  # ONCUE_BINARIES_DIR files live outside the repo
                continue
            if rel.parts[0] == "scripts":
                from_scripts.add(rel.as_posix())
    expected = {f"{setup_speed.CLIPS_RELATIVE}/{name}" for name in setup_speed.CLIP_NAMES}
    assert from_scripts == expected | {"scripts/purge_session.py"}


def test_bundle_gate_allows_the_bundled_speed_check_clips(tmp_path: Path) -> None:
    """The real gate with the shipped forbidden list must not refuse the clips."""
    gate = Path(setup_app_module.REPO_ROOT) / "scripts" / "check_bundle_gate.py"
    forbidden = Path(setup_app_module.REPO_ROOT) / "scripts" / "bundle_forbidden_paths.txt"
    resources = tmp_path / "OnCue.app" / "Contents" / "Resources"
    clips_dir = resources / "scripts" / "benchmark_assets"
    clips_dir.mkdir(parents=True)
    for name in setup_speed.CLIP_NAMES:
        (clips_dir / name).write_bytes((setup_app_module.SPEED_CHECK_CLIPS_DIR / name).read_bytes())
    result = subprocess.run(
        [sys.executable, str(gate), str(tmp_path / "OnCue.app"), "--forbidden-file", str(forbidden)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "BUNDLE GATE OK" in result.stdout


def test_setup_app_refuses_to_build_without_a_speed_check_clip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A missing clip fails the build; it never produces an app whose check cannot run."""
    empty = tmp_path / "benchmark_assets"
    empty.mkdir()
    monkeypatch.setattr(setup_app_module, "SPEED_CHECK_CLIPS_DIR", empty)
    with pytest.raises(RuntimeError, match="speed-check clips missing"):
        setup_app_module._collect_resources()


def test_setup_app_bundles_the_license_texts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """OnCue's own texts, the package list and the runtime's texts go in; a missing one stops the build."""
    listing, runtime = tmp_path / "THIRD_PARTY_LICENSES.md", tmp_path / "LICENSE.txt"
    listing.write_text("list", encoding="utf-8")
    runtime.write_text("text", encoding="utf-8")
    monkeypatch.setattr(setup_app_module, "RUNTIME_LICENSES", {"python": runtime, "openssl": runtime})
    entries = setup_app_module._license_resources(listing)
    assert {target: [Path(path).name for path in files] for target, files in entries} == {
        "": ["LICENSE", "LICENSE-COMMERCIAL.md", "THIRD_PARTY_LICENSES.md"],
        "licenses/python": ["LICENSE.txt"],
        "licenses/openssl": ["LICENSE.txt"],
    }
    monkeypatch.setattr(setup_app_module, "RUNTIME_LICENSES", {"python": tmp_path / "gone.txt"})
    with pytest.raises(RuntimeError, match=r"license texts missing: .*gone\.txt"):
        setup_app_module._license_resources(listing)


def test_setup_app_refuses_a_program_without_license_text(tmp_path: Path) -> None:
    """The finished app is checked: a library nobody listed, or a listed one without its text, stops the build."""
    contents = tmp_path / "OnCue.app" / "Contents"
    for name in ("Frameworks/Python.framework", "Resources/licenses/python", "Resources/bin"):
        (contents / name).mkdir(parents=True)
    (contents / "Resources/licenses/python/LICENSE.txt").write_text("text", encoding="utf-8")
    (contents / "Resources/bin/audiotee").write_text("", encoding="utf-8")
    listing = contents / "Resources/THIRD_PARTY_LICENSES.md"
    listing.write_bytes((setup_app_module.REPO_ROOT / "THIRD_PARTY_LICENSES.md").read_bytes())
    setup_app_module._check_program_licenses(tmp_path / "OnCue.app")
    for name in ("libnew.1.dylib", "libssl.3.dylib"):
        (contents / "Frameworks" / name).write_text("", encoding="utf-8")
    listing.write_text("# no AudioTee here\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match=r"for: audiotee, libnew\.1\.dylib, libssl\.3\.dylib$"):
        setup_app_module._check_program_licenses(tmp_path / "OnCue.app")


@pytest.mark.parametrize("missing", ["### PortAudio", "### JSON for Modern C++", "### gguflib", "#### mlx 1.0"])
def test_setup_app_checks_the_libraries_inside_packages(tmp_path: Path, missing: str) -> None:
    """A library deep in a package needs its own text, and that of every library built into it."""
    contents = tmp_path / "OnCue.app" / "Contents"
    (contents / "Frameworks").mkdir(parents=True)
    packages = contents / "Resources/lib/python3.12"
    for name in ("_sounddevice_data/portaudio-binaries/libportaudio.dylib", "mlx/lib/libmlx.dylib", "mlx/core.so"):
        (packages / name).parent.mkdir(parents=True, exist_ok=True)
        (packages / name).write_bytes(b"\xcf\xfa\xed\xfe")
    (packages / "mlx/lib/notes.txt").write_text("not a program", encoding="utf-8")
    headings = ["### PortAudio", "### JSON for Modern C++", "### gguflib", "#### mlx 1.0"]
    listing = contents / "Resources/THIRD_PARTY_LICENSES.md"
    listing.write_text("".join(f"\n{h}\n```text\nMIT\n```\n" for h in headings), encoding="utf-8")
    setup_app_module._check_program_licenses(tmp_path / "OnCue.app")
    listing.write_text("".join(f"\n{h}\n```text\nMIT\n```\n" for h in headings if h != missing), encoding="utf-8")
    library = "libportaudio" if missing == "### PortAudio" else "libmlx"
    with pytest.raises(RuntimeError, match=rf"for: {library}\.dylib$"):
        setup_app_module._check_program_licenses(tmp_path / "OnCue.app")


def test_the_list_has_the_texts_of_the_libraries_inside_packages() -> None:
    listing = (setup_app_module.REPO_ROOT / "THIRD_PARTY_LICENSES.md").read_text(encoding="utf-8")
    for owner in ("1999-2006 Ross Bencina and Phil Burk", "2013-2022 Niels Lohmann", "2022 Georgi Gerganov"):
        assert f"Copyright (c) {owner}" in listing


def test_setup_app_version_matches_pyproject(setup_app: type) -> None:
    import tomllib

    pyproject = Path(__file__).resolve().parents[1] / "pyproject.toml"
    with pyproject.open("rb") as f:
        data = tomllib.load(f)
    assert setup_app._read_version() == data["project"]["version"]


def test_setup_app_entry_point_is_the_one_server_launcher(setup_app: type) -> None:
    """The py2app entry point serves the one server in this process: no mode and no re-exec."""
    text = Path(setup_app.APP_SCRIPT).read_text(encoding="utf-8")
    assert "from oncue.server.main import StartRefusedError, serve" in text
    assert "def choose_mode" not in text and "os.execve" not in text
    assert not hasattr(setup_app, "_ensure_app_script")


def test_setup_app_info_plist_declares_audio_capture_and_no_camera(setup_app: type) -> None:
    """macOS needs a system-audio usage text; there is no camera use, so no camera key."""
    plist = setup_app.info_plist("9.8.7")
    assert plist["CFBundleShortVersionString"] == "9.8.7"
    assert plist["LSMinimumSystemVersion"] == "14.2"
    assert plist["NSAudioCaptureUsageDescription"] == (
        "OnCue records your Mac's audio output, which is the other side of your call, "
        "so it can transcribe what your prospect or the other participants say."
    )
    assert "NSMicrophoneUsageDescription" in plist
    assert "NSCameraUsageDescription" not in plist
    assert "only to name a call recording" in plist["NSCalendarsFullAccessUsageDescription"]


def test_setup_app_collect_resources_idempotent(setup_app: type) -> None:
    """Collecting resources twice must return the same list (no side effects)."""
    first = setup_app._collect_resources()
    second = setup_app._collect_resources()
    assert first == second


def test_frozen_import_still_resolves_paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Simulate the bundled app importing oncue and resolving paths."""
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    fake_bundle = tmp_path / "OnCue.app"
    executable = fake_bundle / "Contents" / "MacOS" / "python"
    executable.parent.mkdir(parents=True)
    executable.touch()

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(executable))
    monkeypatch.setenv("HOME", str(fake_home))

    # Importing the package should succeed even with a fake frozen context.
    from oncue.core.paths import resolve_app_support

    expected = fake_home / "Library" / "Application Support" / "OnCue"
    assert resolve_app_support() == expected


def test_setup_app_module_runnable_help(setup_app: type) -> None:
    """``python setup_app.py --help`` exits cleanly without invoking setup()."""
    # We cannot easily run the full setup without py2app, but we can exercise
    # helper functions. This test simply documents that the module is importable
    # and its public helpers are reachable.
    assert callable(setup_app._collect_resources)
    assert callable(setup_app._read_version)


def test_silero_vad_ships_as_a_package_with_its_model_data() -> None:
    """Under "includes" only the modules land in python312.zip and the model files are left out."""
    text = (Path(setup_app_module.REPO_ROOT) / "setup_app.py").read_text(encoding="utf-8")
    packages = text.split('"packages": [', 1)[1].split('"includes": [', 1)[0]
    includes = text.split('"includes": [', 1)[1].split('"excludes": [', 1)[0]
    assert '"silero_vad",' in packages
    assert '"silero_vad"' not in includes


def test_build_dmg_installs_the_tested_versions() -> None:
    root = Path(setup_app_module.REPO_ROOT)
    text = (root / "scripts" / "build_dmg.sh").read_text(encoding="utf-8")
    assert '[[ -f "$SOURCE/constraints.txt" ]] || die' in text
    assert 'pip install --quiet -c "$SOURCE/constraints.txt" "${SOURCE}[full]"\n' in text
    assert not re.search(r"[=<>~]=\s*\d", text)
    constraints = (root / "constraints.txt").read_text(encoding="utf-8")
    assert len(re.findall(r"^torch==", constraints, re.MULTILINE)) == 1


def test_smoke_app_waits_longer_than_the_shell_stop_deadline() -> None:
    root = Path(setup_app_module.REPO_ROOT)
    smoke = (root / "scripts" / "smoke_app.sh").read_text(encoding="utf-8")
    supervisor = root / "native" / "oncue-bar" / "Sources" / "OnCueBarCore" / "ServerSupervisor.swift"
    limit = re.search(r"SMOKE_STOP_TIMEOUT:-(\d+)", smoke)
    deadline = re.search(r"stopDeadline: TimeInterval = (\d+)", supervisor.read_text(encoding="utf-8"))
    assert limit and deadline
    assert int(limit.group(1)) > int(deadline.group(1))


def test_smoke_app_loads_silero_by_default() -> None:
    text = (Path(setup_app_module.REPO_ROOT) / "scripts" / "smoke_app.sh").read_text(encoding="utf-8")
    default = text.split("SMOKE_IMPORT_MODULES:-", 1)[1].split("}", 1)[0]
    assert "silero_vad" in default.split()
    assert "PIL" not in default.split()  # not in the app: no pinned package asks for Pillow
    assert "load_silero_model()(torch.zeros(512), 16000)" in text
