"""Notetaker language and message helpers (moved from scripts/record_server.py)."""

from __future__ import annotations

from oncue.core import i18n as core_i18n

# Notetaker labels: the report's neutral labels (self/mic -> Ik / Me, prospect/system ->
# Gesprekspartner / Other). Kept here so postcall.DEFAULT_LABELS, which other callers use,
# stays untouched.
NOTETAKER_LABELS = {
    language: {"self": own, "mic": own, "prospect": other, "system": other}
    for language, (own, other) in core_i18n.NEUTRAL_SPEAKER_LABELS.items()
}
HEADER_TEXT = {
    "nl": {
        "title": "Transcript",
        "date": "Datum",
        "start": "Starttijd",
        "duration": "Duur",
        "empty": "(Geen spraak herkend.)",
        "marker": "Markering",
        "auto_stop": "Opname automatisch gestopt na {seconds} s stilte",
        "tap_lost": "Systeemgeluid weg, de ander is vanaf hier niet opgenomen",
        "tap_reattached": "Systeemgeluid weer opgenomen",
    },
    "en": {
        "title": "Transcript",
        "date": "Date",
        "start": "Start time",
        "duration": "Duration",
        "empty": "(No speech detected.)",
        "marker": "Marker",
        "auto_stop": "Recording stopped automatically after {seconds} s of silence",
        "tap_lost": "System audio lost, the other side is not recorded from here",
        "tap_reattached": "System audio recorded again",
    },
}


def language() -> str:
    from oncue.core.config import I18nConfig, load_env

    load_env()
    language = I18nConfig.from_env().language
    return language if language in core_i18n.supported_languages() else "en"


def msg(key: str, **params: object) -> str:
    """A recorder message from the i18n catalog, in the configured language."""
    return core_i18n.t(f"recorder.{key}", lang=language(), **params)
