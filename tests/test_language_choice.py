"""Installed language choices, live settings and transcription defaults."""

import os
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from oncue.core import env_writer, i18n
from oncue.core.config import CallConfig, TranscriberConfig, build_module_configs, configured_call_language
from oncue.notetaker import i18n as nt_i18n
from oncue.notetaker.api import build_router
from oncue.notetaker.transcription import build_backend
from oncue.websocket.hub_static import mount_static_apps
from tests.test_notetaker_router import _state

ROOT = Path(__file__).resolve().parents[1]
BASE = "http://127.0.0.1:9877"


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(os, "environ", os.environ.copy())
    for key in ("LANGUAGE", "LANGUAGE_SOURCE", "CALL_LANGUAGE", "CALL_LANGUAGE_SOURCE", "WHISPER_LANGUAGE"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text("CALL_LANGUAGE=en\nOTHER=keep\n")
    app = FastAPI()
    app.include_router(build_router(_state(tmp_path, port=lambda: 9877)))
    return TestClient(app, base_url=BASE, client=("127.0.0.1", 50000))


def test_discovery_requires_both_files_and_english(tmp_path):
    y, j = tmp_path / "yaml", tmp_path / "json"
    y.mkdir()
    j.mkdir()
    for code in ("en", "de", "nl"):
        (y / f"{code}.yaml").write_text(f"settings: {{language_native: {code}}}\nmeta: {{beta: true}}\n")
    for code in ("en", "de", "fr"):
        (j / f"{code}.json").write_text("{}")
    found = i18n.discover_languages(y, j)
    assert list(found) == ["de", "en"]
    assert found["de"] == {"code": "de", "native_name": "de", "beta": True}
    with pytest.raises(ValueError, match="English"):
        i18n.discover_languages(tmp_path, j)


@pytest.mark.parametrize("broken_code", ["de", "en"])
@pytest.mark.parametrize(
    "content,reason",
    [
        (b"settings: [", "expected"),
        (b"[]", "not a mapping"),
        (b"", "not a mapping"),
        (b"meta: {}", "settings.language_native"),
        (b"settings: null", "settings.language_native"),
        (b"settings: []", "settings.language_native"),
        (b"settings: {}", "settings.language_native"),
        (b"settings: {language_native: ''}", "settings.language_native"),
        (b"settings: {language_native: '  '}", "settings.language_native"),
        (b"settings: {language_native: null}", "settings.language_native"),
        (b"settings: {language_native: 42}", "settings.language_native"),
        (b"\xff", "utf-8"),
        (None, "Is a directory"),
    ],
)
def test_discovery_skips_broken_catalogue_but_requires_english(tmp_path, caplog, broken_code, content, reason):
    y, j = tmp_path / "yaml", tmp_path / "json"
    y.mkdir()
    j.mkdir()
    broken_path = y / f"{broken_code}.yaml"
    for code in ("en", "de", "nl"):
        (j / f"{code}.json").write_text("{}")
        if code != broken_code:
            (y / f"{code}.yaml").write_text(f"settings: {{language_native: {code}}}\n")
    if content is None:
        broken_path.mkdir()  # Reading a directory exercises a real OSError.
    else:
        broken_path.write_bytes(content)
    if broken_code == "en":
        with pytest.raises(ValueError, match="English.*en.yaml"):
            i18n.discover_languages(y, j)
        assert not caplog.records
    else:
        found = i18n.discover_languages(y, j)
        assert list(found) == ["en", "nl"]
        assert found["en"] == {"code": "en", "native_name": "en", "beta": False}
        assert len(caplog.records) == 1
        record = caplog.records[0]
        assert record.name == i18n.__name__ and record.levelname == "WARNING"
        assert str(broken_path) in record.message and reason in record.message


@pytest.mark.parametrize("meta", ["", "meta: null", "meta: []", "meta: text", "meta: {beta: 'true'}"])
def test_discovery_optional_metadata_defaults_to_non_beta(tmp_path, caplog, meta):
    y, j = tmp_path / "yaml", tmp_path / "json"
    y.mkdir()
    j.mkdir()
    for code in ("en", "de", "nl"):
        (y / f"{code}.yaml").write_text(f"settings: {{language_native: {code}}}\n{meta}\n")
        (j / f"{code}.json").write_text("{}")
    found = i18n.discover_languages(y, j)
    assert list(found) == ["de", "en", "nl"]
    assert all(row == {"code": code, "native_name": code, "beta": False} for code, row in found.items())
    assert not caplog.records


def test_routes_support_all_pairs_and_reject_unknown(client):
    for code in i18n.supported_languages():
        assert client.get(f"/i18n/{code}.json").json()["settings"]["language_native"]
    assert client.get("/i18n/ja.json").status_code == 404
    app = FastAPI()
    mount_static_apps(app, project_root=ROOT)
    hub = TestClient(app)
    assert hub.get("/dashboard/i18n/de.json").status_code == 200
    assert hub.get("/dashboard/i18n/ja.json").status_code == 404


def test_switch_persists_and_applies_without_restart(client):
    assert client.post("/api/settings/language", json={"language": "de"}).json() == {"ok": True}
    config = client.get("/api/config").json()
    assert config["language"] == "de" and config["language_selected"] is True
    assert {row["code"] for row in config["supported_languages"]} == set(i18n.supported_languages())
    text = Path(".env").read_text()
    assert "LANGUAGE=de\n" in text and "OTHER=keep" in text
    assert "CALL_LANGUAGE=de" not in text and "CALL_LANGUAGE_SOURCE=app" not in text
    assert "CALL_LANGUAGE=en\n" in text  # an unmarked value is left alone
    assert client.get("/api/config").json()["call_language"] == ""
    assert nt_i18n.msg("invalid_request") == i18n.t("recorder.invalid_request", lang="de")


def test_app_language_does_not_write_call_language(client):
    Path(".env").write_text("OTHER=keep\n")
    assert client.post("/api/settings/language", json={"language": "en"}).status_code == 200
    text = Path(".env").read_text()
    assert "CALL_LANGUAGE" not in text and os.getenv("CALL_LANGUAGE") is None


def test_app_sourced_call_language_is_cleaned_on_next_language_save(client, monkeypatch):
    Path(".env").write_text("CALL_LANGUAGE=en\nCALL_LANGUAGE_SOURCE=app\nOTHER=keep\n")
    monkeypatch.setenv("CALL_LANGUAGE", "en")
    monkeypatch.setenv("CALL_LANGUAGE_SOURCE", "app")
    assert client.get("/api/config").json()["call_language"] == ""  # Settings shows "Detect automatically"
    assert client.post("/api/settings/language", json={"language": "nl"}).status_code == 200
    text = Path(".env").read_text()
    assert "CALL_LANGUAGE" not in text and "OTHER=keep" in text
    assert os.getenv("CALL_LANGUAGE") is None and os.getenv("CALL_LANGUAGE_SOURCE") is None


def test_user_sourced_call_language_shows_in_config(client, monkeypatch):
    monkeypatch.setenv("CALL_LANGUAGE", "nl")
    monkeypatch.setenv("CALL_LANGUAGE_SOURCE", "user")
    assert client.get("/api/config").json()["call_language"] == "nl"


@pytest.mark.parametrize("code", ["nl", ""])
def test_user_call_language_survives_app_choice(client, code):
    assert client.post("/api/settings/language", json={"call_language": code}).status_code == 200
    assert client.post("/api/settings/language", json={"language": "fr"}).status_code == 200
    assert os.getenv("CALL_LANGUAGE") == (code or None)
    text = Path(".env").read_text()
    assert "CALL_LANGUAGE_SOURCE=user" in text
    if not code:
        assert not any(line.startswith("CALL_LANGUAGE=") for line in text.splitlines())


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"language": None},
        {"language": []},
        {"language": "ja"},
        {"language": "../en"},
        {"language": "/en"},
        {"language": ""},
        {"language": "nl", "call_language": "de"},
    ],
)
def test_invalid_choice_writes_nothing(client, body):
    before = Path(".env").read_text()
    assert client.post("/api/settings/language", json=body).status_code == 400
    assert Path(".env").read_text() == before


def test_local_guard_and_failed_save_are_visible(client, monkeypatch):
    assert (
        client.post(
            "/api/settings/language", json={"language": "nl"}, headers={"origin": "https://elsewhere.invalid"}
        ).status_code
        == 403
    )
    remote = TestClient(client.app, base_url=BASE, client=("203.0.113.2", 50000))
    assert remote.post("/api/settings/language", json={"language": "nl"}).status_code == 403
    before = Path(".env").read_text()

    def fail(*args):
        raise OSError("disk full")

    monkeypatch.setattr(env_writer.os, "replace", fail)
    assert client.post("/api/settings/language", json={"language": "nl"}).status_code == 500
    assert Path(".env").read_text() == before and os.getenv("LANGUAGE") is None


@pytest.mark.parametrize(
    "call,source,whisper,expected",
    [
        (None, None, None, "auto"),
        ("en", None, None, "auto"),
        ("en", "app", None, "auto"),
        ("nl", "user", None, "nl"),
        ("nl", "app", "de", "de"),
    ],
)
def test_after_call_backend_language(client, monkeypatch, call, source, whisper, expected):
    Path(".env").write_text("")
    monkeypatch.setenv("WHISPER_BACKEND", "mlx")
    monkeypatch.setenv("LANGUAGE", "fr")
    if call:
        monkeypatch.setenv("CALL_LANGUAGE", call)
    if source:
        monkeypatch.setenv("CALL_LANGUAGE_SOURCE", source)
    if whisper:
        monkeypatch.setenv("WHISPER_LANGUAGE", whisper)
    assert build_backend().language == expected


@pytest.mark.parametrize(
    "call,source,default,expected",
    [
        (None, None, None, "nl"),
        ("en", "app", None, "nl"),
        ("en", None, None, "nl"),
        ("en", "unknown", None, "nl"),
        ("en", "user", None, "en"),
        (None, "user", None, "nl"),
        (None, None, "en", "en"),
        ("de", None, "en", "en"),
        (None, None, " DE ", "de"),
        (None, None, "", "nl"),
        (None, None, "fr", "nl"),
        (None, None, "../en", "nl"),
    ],
)
def test_live_language_never_follows_the_ui_language(client, monkeypatch, call, source, default, expected):
    monkeypatch.setenv("LANGUAGE", "fr")
    for key, value in (("CALL_LANGUAGE", call), ("CALL_LANGUAGE_SOURCE", source), ("DEFAULT_CALL_LANGUAGE", default)):
        if value is not None:
            monkeypatch.setenv(key, value)
    assert TranscriberConfig.from_env().language == expected
    assert configured_call_language() == expected


def test_live_language_and_explicit_override(client, monkeypatch):
    monkeypatch.setenv("WHISPER_LANGUAGE", "de")
    assert build_module_configs(CallConfig(call_language="nl"))["transcriber"].language == "de"
