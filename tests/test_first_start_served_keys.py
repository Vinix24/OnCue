"""Every first-start key the wizard script names is served by /i18n/{lang}.json in every language.

The wizard runs at /first-start, so its relative `i18n/<lang>.json` fetch reaches the notetaker route,
which serves config/i18n/*.yaml. The dashboard JSON catalogues are a different source: a key that
exists only there renders as a bare key in the wizard (the two system-audio row texts of #528).
"""

# ruff: noqa: F811  (rs/client fixtures come from tests.one_server, used as arguments)
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from tests.one_server import client, rs  # noqa: F401

REPO_ROOT = Path(__file__).resolve().parent.parent
LANGUAGES = ("en", "nl", "de", "fr", "es")


def _wizard_keys() -> set[str]:
    """String literals in first-start.js that are first_start keys of the dashboard catalogue."""
    script = (REPO_ROOT / "dashboard" / "first-start.js").read_text(encoding="utf-8")
    literals = set(re.findall(r"""["']([a-z][a-z0-9_]*)["']""", script))
    dashboard = json.loads((REPO_ROOT / "dashboard" / "i18n" / "en.json").read_text(encoding="utf-8"))
    return literals & set(dashboard["first_start"])


def test_the_wizard_names_the_system_audio_row_keys() -> None:
    # system_audio_unknown and the other row states are built as "system_audio_" + state, not literals.
    assert {"system_audio_unchecked", "system_audio_checking", "system_audio_check"} <= _wizard_keys()


@pytest.mark.parametrize("language", LANGUAGES)
def test_every_wizard_key_is_served_for_the_first_start_page(rs, client, language) -> None:
    served = client.get(f"/i18n/{language}.json").json()["first_start"]
    missing = sorted(key for key in _wizard_keys() if not served.get(key))
    assert not missing, f"/i18n/{language}.json lacks first_start keys the wizard uses: {missing}"


@pytest.mark.parametrize("language", LANGUAGES)
def test_every_first_start_text_is_the_same_as_the_served_one(rs, client, language) -> None:
    dashboard = json.loads((REPO_ROOT / "dashboard" / "i18n" / f"{language}.json").read_text(encoding="utf-8"))
    served = client.get(f"/i18n/{language}.json").json()["first_start"]
    differing = sorted(key for key, text in dashboard["first_start"].items() if served.get(key) != text)
    assert not differing, f"/i18n/{language}.json shows other first_start texts: {differing}"
