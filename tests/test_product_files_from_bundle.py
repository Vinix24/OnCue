"""Product files (never edited by a user) come from the app bundle, never from a stale app-support copy."""

from __future__ import annotations

import importlib
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from oncue.core import i18n, paths

_DETECTION_FILES = (
    "pain_points",
    "objections",
    "opportunities",
    "objection_responses",
    "opportunity_responses",
)
_PRODUCT_FILES = (
    *(f"config/{name}.yaml" for name in _DETECTION_FILES),
    "config/phases.yaml",
    "config/llm_models.yaml",
    "config/eval_model_prices.yaml",
    "data/samples/sample-aha.json",
)


@pytest.fixture
def frozen(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[Path, Path]]:
    """A frozen app: returns (bundle resources dir, app-support dir).

    The fake bundle has no config/i18n, so a message lookup would cache an empty "en" catalog;
    the cache is cleared before and after so that cannot leak into other tests.
    """
    i18n.clear_cache()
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
    yield resources, paths.resolve_app_support()
    i18n.clear_cache()


def _write(root: Path, rel: str, text: str) -> None:
    target = root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")


def test_seed_no_longer_creates_product_files(frozen: tuple[Path, Path]) -> None:
    resources, app_support = frozen
    for rel in (*_PRODUCT_FILES, "config/presets/sales.yaml"):
        _write(resources, rel, "x: 1\n")
    paths.seed_app_support_defaults()
    for rel in _PRODUCT_FILES:
        assert not (app_support / rel).exists(), rel
    assert (app_support / "config/presets/sales.yaml").exists()


def test_detector_config_defaults_point_into_bundle(frozen: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch) -> None:
    resources, app_support = frozen
    for name in _DETECTION_FILES:
        _write(app_support, f"config/{name}.yaml", "old: 1\n")
        monkeypatch.delenv(f"{name.upper()}_CONFIG", raising=False)
    from oncue.core.config import DetectorConfig

    config = DetectorConfig.from_env()
    for name in _DETECTION_FILES:
        assert Path(getattr(config, f"{name}_config")) == resources / f"config/{name}.yaml"


def test_phase_gate_reads_bundle_not_app_support(frozen: tuple[Path, Path]) -> None:
    resources, app_support = frozen
    _write(app_support, "config/phases.yaml", "detection_gating: {}\n")
    _write(resources, "config/phases.yaml", "detection_gating:\n  marker: bundle\n")
    from oncue.modules.detector import phase_gate

    seen: list[Path] = []
    original = phase_gate.load_yaml
    phase_gate.load_yaml = lambda path: (seen.append(Path(path)), original(path))[1]
    try:
        with pytest.raises(Exception):  # the bundle copy has no valid gating values; the path is what counts
            phase_gate.PhaseGate.from_config()
    finally:
        phase_gate.load_yaml = original
    assert seen == [resources / "config/phases.yaml"]


def test_llm_models_readers_return_bundle_version(frozen: tuple[Path, Path]) -> None:
    resources, app_support = frozen
    _write(app_support, "config/llm_models.yaml", "providers:\n  openai:\n    models: [old-model]\n")
    _write(resources, "config/llm_models.yaml", "providers:\n  openai:\n    models: [new-model]\n")
    from oncue.core import ai_services_sync
    from oncue.websocket import hub_wizard

    assert ai_services_sync._yaml_model("openai") == "new-model"
    assert hub_wizard._provider_config()["openai"]["models"] == ["new-model"]


@pytest.mark.parametrize(
    ("module", "attr", "rel"),
    [
        ("oncue.modules.detector.eval_shared", "DEFAULT_PRICES_PATH", "config/eval_model_prices.yaml"),
        ("oncue.modules.detector.card_selection_eval", "DEFAULT_PRICES_PATH", "config/eval_model_prices.yaml"),
        ("oncue.modules.detector.phase_detector", "_DEFAULT_PHASES_PATH", "config/phases.yaml"),
        ("oncue.modules.detector.suggestions", "_CONFIG_DIR", "config"),
    ],
)
def test_module_level_paths_point_into_bundle(
    frozen: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, module: str, attr: str, rel: str
) -> None:
    resources, _ = frozen
    mod = importlib.import_module(module)
    try:
        mod = importlib.reload(mod)
        assert getattr(mod, attr) == resources / rel
    finally:
        monkeypatch.undo()
        importlib.reload(mod)
    assert resources not in getattr(mod, attr).parents  # the module is back on its dev-checkout path


def test_sample_path_is_read_from_bundle(frozen: tuple[Path, Path]) -> None:
    resources, app_support = frozen
    _write(app_support, "data/samples/sample-aha.json", "[]")
    from oncue.sample_aha.player import sample_path_for_language

    assert Path(sample_path_for_language("nl")) == resources / "data/samples/sample-aha.json"
