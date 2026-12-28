"""The packaged app reads shipped config files from its resources, not from Application Support."""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from oncue.core.config import DetectorConfig
from oncue.websocket import hub_api


@pytest.fixture
def resources(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A frozen app with shipped config and an empty Application Support folder."""
    contents = tmp_path / "OnCue.app" / "Contents"
    executable = contents / "MacOS" / "python"
    executable.parent.mkdir(parents=True)
    executable.touch()
    shutil.copytree(Path(__file__).resolve().parents[1] / "config", contents / "Resources" / "config")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(executable))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.delenv("NEGATIVES_CONFIG", raising=False)
    return contents.resolve() / "Resources"


def test_detector_config_finds_the_shipped_negatives(resources: Path) -> None:
    path = Path(DetectorConfig.from_env().negatives_config)
    assert path == resources / "config" / "negatives.yaml"
    assert path.is_file()


def test_presets_endpoint_serves_the_shipped_presets(resources: Path) -> None:
    app = FastAPI()
    app.include_router(hub_api.router)
    response = TestClient(app, raise_server_exceptions=False).get("/api/presets")
    assert response.status_code == 200
    assert response.json()
