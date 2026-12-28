"""The notetaker app menu: entitlement endpoint, shared assets, catalogue texts."""

# ruff: noqa: F811  (rs/client fixtures come from tests.one_server, used as arguments)
from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from oncue.auth.license_format import FEATURE_IDS, FREE_FEATURES, PRO_FEATURES, TIER_FEATURES
from oncue.server import app as server_app
from tests.one_server import BASE, EVIL_ORIGIN, GOOD_ORIGIN, build_one_server, client, rs  # noqa: F401

REPO_ROOT = Path(__file__).resolve().parent.parent


class _Policy:
    def __init__(self, tier: str) -> None:
        self._tier = tier

    def current_tier(self) -> str:
        return self._tier


@pytest.mark.parametrize(
    ("tier", "pro", "features"),
    [
        ("free", False, sorted(FREE_FEATURES)),
        ("pro", True, sorted(TIER_FEATURES["pro"])),
        ("enterprise", True, sorted(TIER_FEATURES["enterprise"])),
        # Fail-closed: an unreadable tier must stay locked, never open.
        ("gold", False, sorted(FREE_FEATURES)),
    ],
)
def test_entitlements_follow_the_policy(tmp_path, monkeypatch, tier, pro, features) -> None:
    monkeypatch.setattr(server_app, "get_feature_policy", lambda: _Policy(tier))  # read when the app is built
    rs = build_one_server(tmp_path, monkeypatch)
    with TestClient(rs.app, base_url=BASE, client=("127.0.0.1", 50000)) as client:
        body = client.get("/api/entitlements", headers=GOOD_ORIGIN).json()
    assert body == {"tier": tier, "pro": pro, "features": features}
    assert set(body["features"]) <= set(FEATURE_IDS)


def test_entitlements_are_local_only_and_refuse_a_foreign_origin(rs) -> None:
    remote = TestClient(rs.app, base_url=BASE, client=("203.0.113.9", 50000))
    assert remote.get("/api/entitlements").status_code == 403
    with TestClient(rs.app, base_url=BASE, client=("127.0.0.1", 50000)) as local:
        assert local.get("/api/entitlements", headers=EVIL_ORIGIN).status_code == 403


def test_shared_stylesheet_and_menu_script_are_served(client) -> None:
    css = client.get("/css/app.css")
    assert css.status_code == 200 and css.headers["content-type"].startswith("text/css")
    assert "--bg: var(--shell-bg)" in css.text and "--secondary: var(--shell-accent)" in css.text
    tokens = client.get("/css/shell-tokens.css")
    assert tokens.status_code == 200 and "--shell-accent: #f97316" in tokens.text
    js = client.get("/js/app-menu.js")
    assert js.status_code == 200 and js.headers["content-type"].startswith("text/javascript")
    assert "formatDuration" in js.text and "/api/entitlements" in js.text
    assert "PRO_UPGRADE_URL" in client.get("/js/constants.js").text


@pytest.mark.parametrize("page", ["library.html", "recorder.html"])
def test_both_pages_load_the_shared_look_and_the_menu(page: str) -> None:
    html = (REPO_ROOT / "dashboard" / page).read_text(encoding="utf-8")
    assert 'class="app-menu"' in html and 'id="app-menu"' in html
    assert 'href="css/app.css' in html and 'src="/js/app-menu.js"' in html
    assert "oncue-loader.css" in html and "oncue-mark.svg" in html


def test_the_menu_lists_only_pro_features_that_are_pro_only() -> None:
    js = (REPO_ROOT / "dashboard" / "notetaker" / "app-menu.js").read_text(encoding="utf-8")
    listed = set(re.findall(r'id: "([a-z][\w.]*)"', js))
    assert listed == {
        "system.autostart",
        "audio.calltap",
        "coaching.deep_insights",
        "presentation.dynamic_slides",
    }
    assert listed <= PRO_FEATURES and listed <= FEATURE_IDS


@pytest.mark.parametrize("language", ["en", "nl"])
def test_menu_section_is_served_and_complete(rs, client, language) -> None:
    menu = client.get(f"/i18n/{language}.json").json()["menu"]
    assert menu["recordings"] and menu["live_coach"] and menu["settings"] and menu["pro"]
    assert menu["available_in_pro"] and menu["close"]
    for key in ("autostart", "calltap", "deep_insights", "dynamic_slides"):
        assert all(menu[f"pro_{key}_{part}"] for part in ("title", "desc", "where")), (language, key)


def test_menu_and_duration_texts_exist_in_both_languages() -> None:
    en, nl = (
        yaml.safe_load((REPO_ROOT / f"config/i18n/{lang}.yaml").read_text(encoding="utf-8")) for lang in ("en", "nl")
    )
    assert set(en["menu"]) == set(nl["menu"]) and all(en["menu"].values()) and all(nl["menu"].values())
    assert (en["library"]["duration_min"], nl["library"]["duration_min"]) == ("{minutes} min", "{minutes} min")
    assert en["library"]["duration_hm"] == "{hours} h {minutes} min"
    assert nl["library"]["duration_hm"] == "{hours} u {minutes} min"
    assert en["menu"]["available_in_pro"] == "Available in OnCue Pro"
    assert nl["menu"]["available_in_pro"] == "Beschikbaar in OnCue Pro"


def test_native_menu_section_is_complete_in_every_language_and_matches_the_swift_keys(client) -> None:
    sources = REPO_ROOT / "native/oncue-bar/Sources"
    model = (sources / "OnCueBarCore/MenuModel.swift").read_text(encoding="utf-8")
    settings = (sources / "OnCueBar/SettingsWindowController.swift").read_text(encoding="utf-8")
    used = set(re.findall(r'text\("([a-z_]+)", "', model)) | set(re.findall(r'menuText\("([a-z_]+)"\)', settings))
    assert {"about", "bring_all_to_front", "settings_window"} <= used
    for language in ("en", "nl", "de", "fr", "es"):
        section = client.get(f"/i18n/{language}.json").json()["native_menu"]
        assert set(section) == used and all(section.values()), language


def test_native_menu_english_catalogue_equals_the_swift_fallback() -> None:
    source = (REPO_ROOT / "native/oncue-bar/Sources/OnCueBarCore/MenuModel.swift").read_text(encoding="utf-8")
    en = yaml.safe_load((REPO_ROOT / "config/i18n/en.yaml").read_text(encoding="utf-8"))["native_menu"]
    fallbacks = dict(re.findall(r'text\("([a-z_]+)", "([^"]+)"\)', source))
    assert fallbacks == {key: value for key, value in en.items() if key != "settings_window"}
