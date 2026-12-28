"""Windows settings reach the main recorder without opening audio devices."""

from pathlib import Path

import pytest

from oncue.audio.recorder_engine import RecorderEngine


@pytest.fixture(autouse=True)
def _isolated_windows_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    for name in ("WINDOWS_CAPTURE_ROUTE", "WINDOWS_ENDPOINT_FOLLOW", "AUDIO_WASAPI_ENDPOINT_NAME"):
        # Register restoration even when load_env later adds an initially absent key.
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)


def test_windows_defaults(tmp_path: Path) -> None:
    config = RecorderEngine(out_dir=tmp_path, streams={})._config

    assert config.windows_endpoint_follow is False
    assert config.wasapi_endpoint_name is None
    assert config.windows_capture_route == "endpoint"


@pytest.mark.parametrize("value, expected", [("true", True), ("false", False), (" YES ", True), ("0", False)])
def test_endpoint_follow_from_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, value: str, expected: bool) -> None:
    monkeypatch.setenv("WINDOWS_ENDPOINT_FOLLOW", value)

    config = RecorderEngine(out_dir=tmp_path, streams={})._config

    assert config.windows_endpoint_follow is expected


@pytest.mark.parametrize("value", ["", "invalid", "2"])
def test_invalid_endpoint_follow_is_rejected(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, value: str) -> None:
    monkeypatch.setenv("WINDOWS_ENDPOINT_FOLLOW", value)

    with pytest.raises(ValueError, match="Invalid bool for WINDOWS_ENDPOINT_FOLLOW"):
        RecorderEngine(out_dir=tmp_path, streams={})


@pytest.mark.parametrize("name", ["USB Headset", ""])
def test_endpoint_name_from_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, name: str) -> None:
    monkeypatch.setenv("AUDIO_WASAPI_ENDPOINT_NAME", name)

    config = RecorderEngine(out_dir=tmp_path, streams={})._config

    assert config.wasapi_endpoint_name == name


@pytest.mark.parametrize("route, expected", [("endpoint", "endpoint"), ("process", "process"), ("", "endpoint")])
def test_capture_route_is_unchanged(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, route: str, expected: str) -> None:
    monkeypatch.setenv("WINDOWS_CAPTURE_ROUTE", route)
    monkeypatch.setenv("WINDOWS_ENDPOINT_FOLLOW", "true")
    monkeypatch.setenv("AUDIO_WASAPI_ENDPOINT_NAME", "USB Headset")

    config = RecorderEngine(out_dir=tmp_path, streams={})._config

    assert config.windows_capture_route == expected
    assert config.windows_endpoint_follow is True
    assert config.wasapi_endpoint_name == "USB Headset"


def test_windows_settings_from_dotenv(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text(
        "WINDOWS_CAPTURE_ROUTE=process\nWINDOWS_ENDPOINT_FOLLOW=true\nAUDIO_WASAPI_ENDPOINT_NAME=USB Headset\n",
        encoding="utf-8",
    )

    config = RecorderEngine(out_dir=tmp_path, streams={})._config

    assert config.windows_capture_route == "process"
    assert config.windows_endpoint_follow is True
    assert config.wasapi_endpoint_name == "USB Headset"


def test_process_environment_wins_over_dotenv(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    (tmp_path / ".env").write_text(
        "WINDOWS_CAPTURE_ROUTE=process\nWINDOWS_ENDPOINT_FOLLOW=true\nAUDIO_WASAPI_ENDPOINT_NAME=USB Headset\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("WINDOWS_CAPTURE_ROUTE", "endpoint")
    monkeypatch.setenv("WINDOWS_ENDPOINT_FOLLOW", "false")
    monkeypatch.setenv("AUDIO_WASAPI_ENDPOINT_NAME", "External Speakers")

    config = RecorderEngine(out_dir=tmp_path, streams={})._config

    assert config.windows_capture_route == "endpoint"
    assert config.windows_endpoint_follow is False
    assert config.wasapi_endpoint_name == "External Speakers"
