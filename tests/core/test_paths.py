"""Tests for application path resolution in dev and frozen .app mode."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from oncue.core import paths


def _repo_root() -> Path:
    """Canonical repo root for assertions.

    Mirrors ``oncue.core.paths._repo_root()`` so tests work from any
    checkout depth (regular clone, nested worktree, etc.).
    """
    here = Path(__file__).resolve()
    for parent in here.parents:
        if (parent / "pyproject.toml").exists():
            return parent
    return here.parents[2]


def _set_fake_home(monkeypatch: pytest.MonkeyPatch, home: Path) -> None:
    """Point ``Path.home()`` at ``home``: Windows reads USERPROFILE, POSIX reads HOME."""
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))


def test_set_fake_home_redirects_path_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _set_fake_home(monkeypatch, tmp_path)
    assert Path.home() == tmp_path


def test_is_frozen_app_accepts_the_py2app_marker(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "frozen", "macosx_app", raising=False)
    assert paths.is_frozen_app() is True


@pytest.mark.parametrize("value", [False, None, ""])
def test_is_frozen_app_false_for_unset_markers(monkeypatch: pytest.MonkeyPatch, value: object) -> None:
    monkeypatch.setattr(sys, "frozen", value, raising=False)
    assert paths.is_frozen_app() is False


def test_is_frozen_app_defaults_to_false_in_dev() -> None:
    assert paths.is_frozen_app() is False


def test_is_packaged_app_accepts_frozen_macos(monkeypatch):
    monkeypatch.setattr(sys, "frozen", "macosx_app", raising=False)
    assert paths.is_packaged_app() is True


@pytest.mark.parametrize("content", [
    None, b"", b"{", b"\xff", b"null", b"[]", b"{}",
    b'{"schema_version":1}', b'{"app_version":"1.0.0"}',
    b'{"schema_version":null,"app_version":"1.0.0"}',
    b'{"schema_version":"1","app_version":"1.0.0"}',
    b'{"schema_version":true,"app_version":"1.0.0"}',
    b'{"schema_version":2,"app_version":"1.0.0"}',
    b'{"schema_version":1,"app_version":null}',
    b'{"schema_version":1,"app_version":42}',
    b'{"schema_version":1,"app_version":"  "}',
])
def test_is_packaged_app_rejects_missing_or_invalid_manifest(tmp_path, monkeypatch, content):
    monkeypatch.delattr(sys, "frozen", raising=False)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "python.exe"))
    if content is not None:
        (tmp_path / "oncue-package.json").write_bytes(content)
    assert paths.is_packaged_app() is False


def test_is_packaged_app_unreadable_manifest_is_not_packaged(tmp_path, monkeypatch, caplog):
    monkeypatch.delattr(sys, "frozen", raising=False)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "python.exe"))
    (tmp_path / "oncue-package.json").mkdir()
    assert paths.is_packaged_app() is False
    assert "packaging manifest" in caplog.text


def test_resolve_app_support_points_to_repo_root_in_dev() -> None:
    base = paths.resolve_app_support()
    assert base == _repo_root()
    assert (base / "pyproject.toml").exists()


def test_resolve_app_path_preserves_relative_layout() -> None:
    assert paths.resolve_app_path("config/pain_points.yaml") == _repo_root() / "config" / "pain_points.yaml"
    assert paths.resolve_app_path("data/sessions") == _repo_root() / "data" / "sessions"
    assert paths.resolve_app_path(".vnx-data/sessions.db") == _repo_root() / ".vnx-data" / "sessions.db"


def test_resolve_app_path_rejects_absolute() -> None:
    with pytest.raises(ValueError, match="relative path required"):
        paths.resolve_app_path("/tmp/absolute")


def test_resolve_app_resource_rejects_absolute() -> None:
    with pytest.raises(ValueError, match="relative path required"):
        paths.resolve_app_resource("/tmp/absolute")


@pytest.mark.skipif(sys.platform != "win32", reason="Windows path anchors")
@pytest.mark.parametrize("rooted", ["C:\\x", "\\x", "/x"])
def test_windows_rooted_paths_are_rejected(rooted: str) -> None:
    for resolve in (paths.resolve_app_path, paths.resolve_app_resource):
        with pytest.raises(ValueError, match="relative path required"):
            resolve(rooted)


def test_resolve_app_path_is_stable_across_cwd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Changing cwd must not change resolved paths (the whole point of the helper)."""
    expected = _repo_root() / "config" / "pain_points.yaml"
    monkeypatch.chdir(tmp_path)
    assert paths.resolve_app_path("config/pain_points.yaml") == expected


def test_simulated_frozen_mode_uses_app_support(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """When sys.frozen is True paths resolve to ~/Library/Application Support."""
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    fake_bundle = tmp_path / "OnCue.app"
    executable = fake_bundle / "Contents" / "MacOS" / "python"
    executable.parent.mkdir(parents=True)
    executable.touch()

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(executable))
    _set_fake_home(monkeypatch, fake_home)

    expected_base = fake_home / "Library" / "Application Support" / "OnCue"
    assert paths.resolve_app_support() == expected_base
    assert paths.resolve_app_path("config/pain_points.yaml") == expected_base / "config" / "pain_points.yaml"
    expected_resource = fake_bundle / "Contents" / "Resources" / "dashboard" / "index.html"
    assert paths.resolve_app_resource("dashboard/index.html") == expected_resource


def test_ensure_app_support_tree_creates_directories(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    fake_bundle = tmp_path / "OnCue.app"
    executable = fake_bundle / "Contents" / "MacOS" / "python"
    executable.parent.mkdir(parents=True)
    executable.touch()

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(executable))
    _set_fake_home(monkeypatch, fake_home)

    paths.ensure_app_support_tree()
    base = paths.resolve_app_support()
    for subdir in (".vnx-data", ".vnx-data/audit", "config", "data/sessions", "data/logs"):
        assert (base / subdir).is_dir()


def test_seed_app_support_defaults_copies_bundled_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """First-run seeding copies the editable presets; product files stay in the bundle."""
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    fake_bundle = tmp_path / "OnCue.app"
    resources = fake_bundle / "Contents" / "Resources"
    resources.mkdir(parents=True)
    executable = fake_bundle / "Contents" / "MacOS" / "python"
    executable.parent.mkdir(parents=True)
    executable.touch()

    # Create fake bundled defaults.
    (resources / "config").mkdir()
    (resources / "config" / "pain_points.yaml").write_text("test: yes\n", encoding="utf-8")
    (resources / "config" / "presets").mkdir()
    (resources / "config" / "presets" / "coach.yaml").write_text("preset: yes\n", encoding="utf-8")
    (resources / "data" / "samples").mkdir(parents=True)
    (resources / "data" / "samples" / "sample-aha.json").write_text("{}", encoding="utf-8")

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(executable))
    _set_fake_home(monkeypatch, fake_home)

    paths.seed_app_support_defaults()
    base = paths.resolve_app_support()
    assert (base / "config" / "presets" / "coach.yaml").read_text(encoding="utf-8") == "preset: yes\n"
    assert not (base / "config" / "pain_points.yaml").exists()
    assert not (base / "data" / "samples" / "sample-aha.json").exists()


def test_seed_app_support_defaults_is_no_op_in_dev(monkeypatch: pytest.MonkeyPatch) -> None:
    """Seeding must not touch the repo in dev mode."""
    # is_frozen_app is False by default; the function should return immediately.
    paths.seed_app_support_defaults()
    assert paths.is_frozen_app() is False


# --- Installed (non-editable) package mode -----------------------------------
#
# A plain `pip install .` has no pyproject.toml reachable from paths.py (only
# the oncue package itself is copied into site-packages), and is not
# frozen either. Simulated here via monkeypatch on the module-private
# _find_repo_root() rather than by faking a whole site-packages tree.


def test_installed_package_root_is_two_parents_up() -> None:
    assert paths._installed_package_root() == Path(paths.__file__).resolve().parent.parent  # noqa: SLF001


def test_installed_mode_resolves_resources_inside_the_package(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(paths, "_find_repo_root", lambda: None)

    expected = paths._installed_package_root() / "_resources" / "dashboard" / "index.html"  # noqa: SLF001
    assert paths.resolve_app_resource("dashboard/index.html") == expected


def test_installed_mode_never_writes_app_support_inside_the_package(monkeypatch: pytest.MonkeyPatch) -> None:
    """Regression: a plain `pip install .` must not write data/ into site-packages."""
    monkeypatch.setattr(paths, "_find_repo_root", lambda: None)

    base = paths.resolve_app_support()
    package_root = paths._installed_package_root()  # noqa: SLF001
    assert base != package_root
    assert package_root not in base.parents
    assert base not in package_root.parents


def test_installed_mode_macos_uses_application_support(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(paths, "_find_repo_root", lambda: None)
    monkeypatch.setattr(sys, "platform", "darwin")
    _set_fake_home(monkeypatch, tmp_path)

    assert paths.resolve_app_support() == tmp_path / "Library" / "Application Support" / "OnCue"


def test_installed_mode_windows_uses_localappdata(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(paths, "_find_repo_root", lambda: None)
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "AppData" / "Local"))

    assert paths.resolve_app_support() == tmp_path / "AppData" / "Local" / "OnCue"


def test_installed_mode_windows_falls_back_without_localappdata(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(paths, "_find_repo_root", lambda: None)
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    _set_fake_home(monkeypatch, tmp_path)

    assert paths.resolve_app_support() == tmp_path / "AppData" / "Local" / "OnCue"


def test_installed_mode_linux_uses_xdg_data_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(paths, "_find_repo_root", lambda: None)
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg-data"))

    assert paths.resolve_app_support() == tmp_path / "xdg-data" / "OnCue"


def test_installed_mode_linux_falls_back_without_xdg(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(paths, "_find_repo_root", lambda: None)
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    _set_fake_home(monkeypatch, tmp_path)

    assert paths.resolve_app_support() == tmp_path / ".local" / "share" / "OnCue"


def test_seed_app_support_defaults_seeds_installed_package_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An installed (non-editable) package also seeds only the presets on first run."""
    fake_package_root = tmp_path / "site-packages" / "oncue"
    resources = fake_package_root / "_resources"
    (resources / "config").mkdir(parents=True)
    (resources / "config" / "pain_points.yaml").write_text("test: yes\n", encoding="utf-8")
    (resources / "config" / "presets").mkdir()
    (resources / "config" / "presets" / "coach.yaml").write_text("preset: yes\n", encoding="utf-8")
    (resources / "data" / "samples").mkdir(parents=True)
    (resources / "data" / "samples" / "sample-aha.json").write_text("{}", encoding="utf-8")

    fake_home = tmp_path / "home"
    fake_home.mkdir()

    monkeypatch.setattr(paths, "_find_repo_root", lambda: None)
    monkeypatch.setattr(paths, "_installed_package_root", lambda: fake_package_root)
    monkeypatch.setattr(sys, "platform", "darwin")
    _set_fake_home(monkeypatch, fake_home)

    paths.seed_app_support_defaults()
    base = paths.resolve_app_support()
    assert (base / "config" / "presets" / "coach.yaml").read_text(encoding="utf-8") == "preset: yes\n"
    assert not (base / "config" / "pain_points.yaml").exists()
    assert not (base / "data" / "samples" / "sample-aha.json").exists()
