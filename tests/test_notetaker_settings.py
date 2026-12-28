"""The notetaker settings window: Recording values, What's new and the shared AI form."""

# ruff: noqa: F811  (the rs fixture comes from tests.one_server, used as an argument)
from __future__ import annotations

import os
import threading
import time
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from oncue.core import notetaker_settings
from oncue.notetaker import api as nt_api
from oncue.notetaker import settings_api
from tests.one_server import BASE, EVIL_ORIGIN, GOOD_ORIGIN, PORT, rs  # noqa: F401
from tests.test_notetaker_router import _state

REPO_ROOT = Path(__file__).resolve().parent.parent
MICS = [{"index": 3, "name": "Desk mic", "max_input_channels": 1}, {"index": 4, "name": "Out", "max_input_channels": 0}]


@pytest.fixture
def client(rs, tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text("OTHER=keep\n", encoding="utf-8")
    monkeypatch.setattr("oncue.core.env_writer._default_env_path", lambda: env)
    monkeypatch.setattr(settings_api, "list_audio_devices", lambda: MICS)
    for name in ("MIC_INPUT_DEVICE", "NOTETAKER_KEEP_AUDIO", "NOTETAKER_AUTOSTART"):
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)
    # Fresh env keys written by the route must not leak into other tests.
    monkeypatch.setattr(os, "environ", os.environ.copy())
    with TestClient(rs.app, base_url=BASE, client=("127.0.0.1", 50000)) as c:
        c.env_file = env
        yield c


def test_recording_values_round_trip(client) -> None:
    body = {"mic": "3", "keep_audio": False, "autostart": True}
    assert client.post("/api/settings/recording", json=body, headers=GOOD_ORIGIN).json() == {"ok": True}
    assert client.get("/api/settings/recording", headers=GOOD_ORIGIN).json() == {
        "mic": "3",
        "keep_audio": False,
        "autostart": True,
        "calendar_context": False,
        "calendar_ics": {"supported": False, "present": False},
    }
    text = client.env_file.read_text(encoding="utf-8")
    assert "MIC_INPUT_DEVICE=3" in text and "NOTETAKER_KEEP_AUDIO=false" in text and "OTHER=keep" in text


@pytest.mark.parametrize(
    "body",
    [
        {"mic": "3", "LLM_PROVIDER": "x"},
        {},
        {"mic": "4"},
        {"mic": "../etc"},
        {"keep_audio": "false"},
    ],
)
def test_recording_refuses_unknown_keys_and_bad_values_and_writes_nothing(client, body) -> None:
    response = client.post("/api/settings/recording", json=body, headers=GOOD_ORIGIN)
    assert response.status_code == 400
    assert client.env_file.read_text(encoding="utf-8") == "OTHER=keep\n"


def test_recording_is_local_only(client) -> None:
    assert client.post("/api/settings/recording", json={"keep_audio": True}, headers=EVIL_ORIGIN).status_code == 403


def test_a_failed_write_is_a_visible_500(client, monkeypatch) -> None:
    def broken(updates):
        raise OSError("disk full")

    monkeypatch.setattr(notetaker_settings, "apply_recording", broken)
    assert client.post("/api/settings/recording", json={"keep_audio": True}, headers=GOOD_ORIGIN).status_code == 500


def test_configured_mic_is_used_only_while_the_device_exists(client, monkeypatch) -> None:
    monkeypatch.setenv("MIC_INPUT_DEVICE", "3")
    assert settings_api.configured_mic() == 3
    monkeypatch.setenv("MIC_INPUT_DEVICE", "7")
    assert settings_api.configured_mic() is None


def test_whats_new_returns_the_current_versions_section(client) -> None:
    from oncue import __version__

    body = client.get("/api/settings/whats-new", headers=GOOD_ORIGIN).json()
    assert body["version"] == __version__
    assert "## [" not in body["text"]


def test_whats_new_section_parsing(tmp_path) -> None:
    log = tmp_path / "CHANGELOG.md"
    log.write_text(
        "# C\n\n## [Unreleased]\n\nx\n\n## [1.2.0] — d\n\n### Added\n\n- one\n\n## [1.1.0] — d\n\n- old\n",
        encoding="utf-8",
    )
    assert notetaker_settings.whats_new(log, "1.2.0") == "### Added\n\n- one"
    assert notetaker_settings.whats_new(log, "9.9.9") is None


def test_whats_new_missing_file_is_404_and_unreadable_file_is_500(rs, tmp_path) -> None:
    from fastapi import FastAPI

    (tmp_path / "dashboard").mkdir()
    state = _state(tmp_path, dashboard_dir=tmp_path / "dashboard", port=lambda: PORT)
    app = FastAPI()
    app.include_router(nt_api.build_router(state))
    with TestClient(app, base_url=BASE, client=("127.0.0.1", 50000)) as c:
        assert c.get("/api/settings/whats-new", headers=GOOD_ORIGIN).status_code == 404
        (tmp_path / "CHANGELOG.md").mkdir()  # exists but cannot be read as a file
        assert c.get("/api/settings/whats-new", headers=GOOD_ORIGIN).status_code == 500


def test_whats_new_missing_section_and_file_are_visible_failures(rs, tmp_path) -> None:
    from fastapi import FastAPI

    (tmp_path / "dashboard").mkdir()
    state = _state(tmp_path, dashboard_dir=tmp_path / "dashboard", port=lambda: PORT)
    app = FastAPI()
    app.include_router(nt_api.build_router(state))
    with TestClient(app, base_url=BASE, client=("127.0.0.1", 50000)) as c:
        assert c.get("/api/settings/whats-new", headers=GOOD_ORIGIN).status_code == 404
        (tmp_path / "CHANGELOG.md").write_text("## [0.0.1] — d\n\n- x\n", encoding="utf-8")
        assert c.get("/api/settings/whats-new", headers=GOOD_ORIGIN).status_code == 404


def test_pages_assets_and_catalogue(client) -> None:
    from oncue import __version__

    assert client.get("/api/config").json()["version"] == __version__
    for page in ("/", "/record"):
        html = client.get(page).text
        assert "/js/settings.js" in html and "/css/settings.css" in html and "/js/provider-form.js" in html
    for asset in ("/js/settings.js", "/js/provider-form.js"):
        assert client.get(asset).status_code == 200
    assert client.get("/css/settings.css").headers["content-type"].startswith("text/css")
    assert client.get("/i18n/en.json").json()["settings"]["tab_whats_new"] == "What's new"
    assert client.get("/i18n/nl.json").json()["settings"]["tab_appearance"] == "Weergave"


def test_catalogues_have_the_same_settings_keys_and_the_dutch_tab_names() -> None:
    def load(lang: str) -> dict:
        return yaml.safe_load((REPO_ROOT / f"config/i18n/{lang}.yaml").read_text(encoding="utf-8"))

    en, nl = load("en"), load("nl")
    assert set(en["settings"]) == set(nl["settings"])
    assert nl["settings"]["tab_about"] == "Over OnCue" and nl["settings"]["update_button"] == "Controleer op updates"


def test_the_ai_tab_lists_services_the_wizard_keeps_its_form_and_the_menu_opens_settings() -> None:
    def read(path: str) -> str:
        return (REPO_ROOT / path).read_text(encoding="utf-8")

    settings, form, wizard = (
        read("dashboard/notetaker/settings.js"),
        read("dashboard/notetaker/provider-form.js"),
        read("dashboard/first-start.js"),
    )
    assert "OnCueAiServices.render" in settings and "OnCueProviderForm" not in settings
    assert "OnCueProviderForm.build" in wizard
    assert "/provider" not in wizard.replace("/provider-form", "") and "/provider-options" not in settings
    assert form.count('API + "/provider-options"') == 1 and form.count('API + "/provider"') == 1
    assert "OnCueSettings.open(settings)" in read("dashboard/notetaker/app-menu.js")
    for needle in ('event.key === "Escape"', 'event.key === ","', '"aria-modal", "true"', "opener.focus()"):
        assert needle in settings


def test_overlapping_saves_leave_env_file_and_environ_in_agreement(client, monkeypatch) -> None:
    real = notetaker_settings.set_env_var

    def slow(key: str, value: str) -> None:
        real(key, value)
        if value == "true":
            time.sleep(0.3)  # the window between the .env write and the os.environ update

    monkeypatch.setattr(notetaker_settings, "set_env_var", slow)
    first = threading.Thread(target=notetaker_settings.apply_recording, args=({"NOTETAKER_KEEP_AUDIO": "true"},))
    second = threading.Thread(target=notetaker_settings.apply_recording, args=({"NOTETAKER_KEEP_AUDIO": "false"},))
    first.start()
    time.sleep(0.1)
    second.start()
    first.join()
    second.join()
    in_file = "NOTETAKER_KEEP_AUDIO=false" in client.env_file.read_text(encoding="utf-8")
    assert in_file and os.environ["NOTETAKER_KEEP_AUDIO"] == "false"


@pytest.mark.parametrize(
    ("provider", "base_url", "trust", "tier"),
    [
        ("ollama", "http://10.0.0.5:11434/v1", None, "public"),
        ("ollama", "http://127.0.0.1:11434/v1", None, "local"),
        ("azure", None, None, "public"),
        ("vertex", None, None, "public"),
        ("azure", None, "true", "tenant"),
        ("vertex", None, "true", "tenant"),
        ("openrouter", None, "true", "public"),
    ],
)
def test_provider_options_tag_follows_the_privacy_gate_tier(
    client, monkeypatch, provider, base_url, trust, tier
) -> None:
    for name, value in (("OLLAMA_BASE_URL", base_url), ("TRUST_OWN_TENANT", trust)):
        monkeypatch.setenv(name, value or "")
        if value is None:
            monkeypatch.delenv(name)
    response = client.get("/api/first-start/provider-options", headers=GOOD_ORIGIN)
    assert response.status_code == 200
    assert {option["id"]: option["tier"] for option in response.json()["options"]}[provider] == tier
