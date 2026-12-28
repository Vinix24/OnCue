"""Texts shown on Windows too must not say "this Mac"; the UI polish pieces keep their markup."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

_ROOT = Path(__file__).resolve().parents[1]
_LANGS = ("en", "nl", "de", "es", "fr")
_MAC_WORDS = re.compile(r"\bMacs?\b")
_NEUTRAL_KEYS = ("key_hint", "privacy_local", "provider_kind_local", "voice_allow", "silent_tap", "import_unsupported")


def _catalog(lang: str) -> dict:
    return yaml.safe_load((_ROOT / "config" / "i18n" / f"{lang}.yaml").read_text(encoding="utf-8"))


def _find(catalog: dict, key: str) -> list[str]:
    found: list[str] = []

    def walk(node: object) -> None:
        if isinstance(node, dict):
            for name, value in node.items():
                if name == key and isinstance(value, str):
                    found.append(value)
                else:
                    walk(value)

    walk(catalog)
    return found


def _read(*parts: str) -> str:
    return _ROOT.joinpath(*parts).read_text(encoding="utf-8")


@pytest.mark.parametrize("lang", _LANGS)
@pytest.mark.parametrize("key", _NEUTRAL_KEYS)
def test_shared_texts_do_not_name_a_mac(lang: str, key: str) -> None:
    values = _find(_catalog(lang), key)
    assert values, f"{lang}: {key} is missing"
    for value in values:
        assert not _MAC_WORDS.search(value), f"{lang}: {key} still says Mac: {value}"


@pytest.mark.parametrize("lang", _LANGS)
def test_provider_none_label_exists(lang: str) -> None:
    values = _find(_catalog(lang), "provider_none")
    assert len(values) == 1 and values[0].strip()


def test_settings_panels_get_a_heading_and_a_width_limit() -> None:
    assert 'mk("h2", "st-title"' in _read("dashboard", "notetaker", "settings.js")
    assert re.search(r"\.st-body\s*\{[^}]*max-width:\s*640px", _read("dashboard", "css", "settings.css"))


def test_every_settings_save_is_a_primary_button() -> None:
    js = _read("dashboard", "notetaker", "settings.js")
    ai = _read("dashboard", "notetaker", "ai-services.js")
    for key in ("ai_key_set", "ai_add_submit"):
        assert f'mk("button", "btn primary", st("{key}")' in ai
    assert 'mk("button", "btn primary", st("calendar_ics_save")' in js
    assert re.search(r"\.btn\.primary\s*\{", _read("dashboard", "css", "app.css"))


def test_trash_actions_are_not_pinned_to_one_percent_width() -> None:
    css = _read("dashboard", "css", "app.css")
    assert re.search(r"^td\.row-actions\s*\{[^}]*width:\s*1%", css, re.M)
    assert not re.search(r"^\.row-actions\s*\{[^}]*width:\s*1%", css, re.M)


def test_the_recordings_table_menu_stays_a_table_cell() -> None:
    css = _read("dashboard", "css", "app.css")
    assert re.search(r"^td\.row-actions\s*\{[^}]*display:\s*table-cell", css, re.M)
    assert re.search(r"^\.rec-table th\s*\{\s*padding:\s*8px 8px;", css, re.M)
    assert re.search(r"^\.rec-table td\s*\{\s*padding:\s*12px 8px;", css, re.M)
