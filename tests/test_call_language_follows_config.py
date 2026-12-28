"""A start-call payload without ``language`` follows the configured CALL_LANGUAGE."""

from __future__ import annotations

import pytest

from oncue.__main__ import _parse_call_config
from oncue.core import i18n
from oncue.core.config import build_module_configs

EN_VOCAB = "config/transcription_vocabulary_en.yaml"
NL_VOCAB = "config/transcription_vocabulary.yaml"


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("LANGUAGE", "CALL_LANGUAGE", "WHISPER_LANGUAGE", "WHISPER_VOCABULARY_CONFIG"):
        monkeypatch.delenv(name, raising=False)
    i18n.clear_cache()


def _resolve(payload: dict) -> tuple[str, str, str]:
    call = _parse_call_config(payload)
    transcriber = build_module_configs(call)["transcriber"]
    return call.call_language, transcriber.language, transcriber.vocabulary_config


def test_install_without_a_choice_is_dutch_everywhere() -> None:
    assert _resolve({}) == ("nl", "nl", NL_VOCAB)


def test_call_language_nl_without_payload_language_is_dutch_everywhere(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DEFAULT_CALL_LANGUAGE", "en")
    monkeypatch.setenv("CALL_LANGUAGE", "nl")
    monkeypatch.setenv("CALL_LANGUAGE_SOURCE", "user")
    assert _resolve({}) == ("nl", "nl", NL_VOCAB)


def test_payload_language_nl_on_english_install_gives_dutch(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DEFAULT_CALL_LANGUAGE", "en")
    assert _resolve({"language": "nl"}) == ("nl", "nl", NL_VOCAB)


@pytest.mark.parametrize("payload", [{"language": ""}, {"language": "   "}, {"language": 5}])
def test_empty_or_invalid_language_falls_back_to_configured(payload: dict) -> None:
    assert _resolve(payload) == ("nl", "nl", NL_VOCAB)


@pytest.mark.parametrize("payload", [{}, {"language": "nl"}, {"language": "en"}])
def test_explicit_vocabulary_config_wins(
    monkeypatch: pytest.MonkeyPatch, payload: dict
) -> None:
    monkeypatch.setenv("WHISPER_VOCABULARY_CONFIG", "config/custom_vocab.yaml")
    assert _resolve(payload)[2] == "config/custom_vocab.yaml"
