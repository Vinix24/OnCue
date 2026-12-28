"""Detection routers follow the configured call language (Dutch without a user choice).

Before this, ``PainPointRouter`` and ``ObjectionRouter`` defaulted to ``"nl"``,
so a call that did not pass a language (the ``DetectionPipeline`` fallback)
loaded Dutch routes although a fresh install is English. An explicit language
still wins, which is what production passes today.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from oncue.core.config import DetectorConfig
from oncue.modules.detector.objection_detector import ObjectionDetector, ObjectionRouter
from oncue.modules.detector.router import (
    PainPointRouter,
    _load_routes,
    _resolve_localized_config_path,
)

# The curated response packs are Pro content and are absent from the OSS export.
_requires_curated_pack = pytest.mark.skipif(
    not (Path(__file__).resolve().parent.parent / "config" / "objection_responses.yaml").exists(),
    reason="curated Pro response pack absent (OSS export ships detection without the paid kaartenbak)",
)


@pytest.fixture(autouse=True)
def _clean_language_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("LANGUAGE", "CALL_LANGUAGE", "WHISPER_LANGUAGE"):
        monkeypatch.delenv(name, raising=False)
    # Only a user-sourced CALL_LANGUAGE is a choice; these tests set one.
    monkeypatch.setenv("CALL_LANGUAGE_SOURCE", "user")


def test_pain_point_router_defaults_to_the_configured_call_language(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CALL_LANGUAGE", "en")
    router = PainPointRouter(DetectorConfig.from_env())

    names = {route.name for route in router.routes}
    assert router.language == "en"
    assert "quote_process" in names
    assert "offerteproces" not in names


def test_objection_router_defaults_to_the_configured_call_language(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CALL_LANGUAGE", "en")
    router = ObjectionRouter(DetectorConfig.from_env())

    names = {route.name for route in router.routes}
    assert router.language == "en"
    assert "price" in names
    assert "prijs" not in names


@pytest.mark.parametrize("router_class", [PainPointRouter, ObjectionRouter])
def test_router_without_a_language_falls_back_to_english(router_class) -> None:
    router = router_class(DetectorConfig(call_language=""))

    assert router.language == "en"
    names = {route.name for route in router.routes}
    assert ("quote_process" if router_class is PainPointRouter else "price") in names


def test_an_explicit_language_still_wins(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CALL_LANGUAGE", "en")
    config = DetectorConfig.from_env()

    pain_router = PainPointRouter(config, language="nl")
    objection_router = ObjectionRouter(config, language="nl")

    assert pain_router.language == "nl"
    assert "offerteproces" in {route.name for route in pain_router.routes}
    assert objection_router.language == "nl"
    assert "prijs" in {route.name for route in objection_router.routes}


def test_load_routes_without_language_follows_the_configured_call_language(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CALL_LANGUAGE", "nl")
    assert "offerteproces" in {route.name for route in _load_routes("config/pain_points.yaml")}

    monkeypatch.setenv("CALL_LANGUAGE", "en")
    assert "quote_process" in {route.name for route in _load_routes("config/pain_points.yaml")}


def test_localized_config_path_defaults_to_the_configured_language(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CALL_LANGUAGE", "de")
    assert _resolve_localized_config_path("config/pain_points.yaml") == "config/pain_points_de.yaml"

    monkeypatch.delenv("CALL_LANGUAGE", raising=False)
    assert _resolve_localized_config_path("config/pain_points.yaml") == "config/pain_points.yaml"

    monkeypatch.setenv("DEFAULT_CALL_LANGUAGE", "en")
    assert _resolve_localized_config_path("config/pain_points.yaml") == "config/pain_points_en.yaml"


@_requires_curated_pack
def test_load_responses_without_language_follows_the_configured_call_language(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CALL_LANGUAGE", "en")
    # The English pack holds only the six sales responses; the Dutch base file
    # also carries the cold-call rebuttals.
    assert len(ObjectionDetector._load_responses("config/objection_responses.yaml")) == 6
