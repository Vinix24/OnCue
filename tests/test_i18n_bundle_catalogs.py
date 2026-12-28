"""The UI text catalogs come from the app bundle, never from a stale app-support copy."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from oncue.core import i18n, paths


@pytest.fixture(autouse=True)
def _reset_i18n(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(i18n, "_CATALOG_DIR_OVERRIDE", None)
    i18n.clear_cache()
    yield
    i18n.clear_cache()


def _frozen_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    resources = tmp_path / "OnCue.app" / "Contents" / "Resources"
    executable = tmp_path / "OnCue.app" / "Contents" / "MacOS" / "python"
    executable.parent.mkdir(parents=True)
    executable.touch()
    resources.mkdir(parents=True)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(executable))
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    return resources


def test_frozen_app_reads_new_key_from_bundle_not_stale_app_support(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    resources = _frozen_app(tmp_path, monkeypatch)
    (resources / "config" / "i18n").mkdir(parents=True)
    (resources / "config" / "i18n" / "en.yaml").write_text(
        'menu:\n  recordings: "Recordings"\n  new_key: "From the bundle"\n', encoding="utf-8"
    )
    stale = paths.resolve_app_support() / "config" / "i18n"
    stale.mkdir(parents=True)
    (stale / "en.yaml").write_text('menu:\n  recordings: "Recordings"\n', encoding="utf-8")

    assert i18n._catalog_dir() == resources / "config" / "i18n"
    assert i18n.t("menu.new_key", lang="en") == "From the bundle"


def test_seed_does_not_create_i18n_in_app_support(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    resources = _frozen_app(tmp_path, monkeypatch)
    (resources / "config" / "i18n").mkdir(parents=True)
    (resources / "config" / "i18n" / "en.yaml").write_text("a: b\n", encoding="utf-8")
    (resources / "config" / "presets").mkdir()
    (resources / "config" / "presets" / "sales.yaml").write_text("x: 1\n", encoding="utf-8")

    paths.seed_app_support_defaults()

    base = paths.resolve_app_support()
    assert (base / "config" / "presets" / "sales.yaml").exists()
    assert not (base / "config" / "i18n").exists()


def test_catalog_dir_override_still_wins(tmp_path: Path) -> None:
    i18n.set_catalog_dir(tmp_path)
    try:
        assert i18n._catalog_dir() == tmp_path
    finally:
        i18n.set_catalog_dir(None)
