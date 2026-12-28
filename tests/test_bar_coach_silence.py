"""The bar page shows the Live coach state and the silence question (plan 3.7, 1.9)."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
BAR = (ROOT / "dashboard" / "bar.html").read_text(encoding="utf-8")


def test_the_silence_question_reads_the_pending_state_from_the_ws_state() -> None:
    assert "applySilence(msg.silence_prompt || null)" in BAR
    assert 'prompt.state === "pending"' in BAR
    # reuses the consent overlay, no new layout
    assert 'barEl.classList.toggle("prompting", !!consent || !!silence)' in BAR
    assert BAR.count('id="consent"') == 1


def test_the_two_answers_post_to_the_silence_endpoint() -> None:
    assert '"/api/recording/silence-answer"' in BAR
    assert 'answerSilence(answer === "yes" ? "keep" : "stop")' in BAR
    assert "JSON.stringify({ answer })" in BAR
    for key in ("silence_question", "silence_keep", "silence_stop"):
        assert f'tr("{key}")' in BAR


def test_a_refused_answer_is_shown_not_treated_as_success() -> None:
    assert "if (!res.ok || body.ok !== true) throw" in BAR
    assert "silenceError = true" in BAR and 'tr("silence_failed")' in BAR


def test_a_dropped_connection_clears_the_question_and_the_coach_state() -> None:
    close = BAR[BAR.index("ws.onclose") :]
    assert "applySilence(null)" in close.split("setTimeout")[0]
    assert "coachState = null" in close.split("setTimeout")[0]


def test_the_coach_indicator_follows_on_and_armed_without_a_button() -> None:
    assert 'id="coach"' in BAR and "coachState = msg.coach || null" in BAR
    assert "coachState.armed && !coachState.on" in BAR
    assert 'window.t("library.coach_waiting")' in BAR
    assert "coach_toggle" not in BAR


def test_every_key_the_bar_uses_exists_in_both_catalogs() -> None:
    for lang in ("en", "nl"):
        cat = yaml.safe_load((ROOT / "config" / "i18n" / f"{lang}.yaml").read_text(encoding="utf-8"))
        for key in ("silence_question", "silence_keep", "silence_stop", "silence_failed"):
            assert cat["recorder"][key]
        assert cat["menu"]["live_coach"] and cat["library"]["coach_waiting"]


@pytest.mark.parametrize("language", ["en", "nl", "de", "fr", "es"])
def test_both_meter_names_exist(language: str) -> None:
    cat = yaml.safe_load((ROOT / "config" / "i18n" / f"{language}.yaml").read_text(encoding="utf-8"))
    assert cat["recorder"]["meter_self"] and cat["recorder"]["meter_prospect"]


def test_the_meters_never_show_a_raw_track_name() -> None:
    assignments = [line.strip() for line in BAR.splitlines() if 'querySelector(".name").textContent' in line]
    translated = 'label === "self" || label === "prospect" ? tr("meter_" + label) : label;'
    assert assignments == [f'el.querySelector(".name").textContent = {translated}']


def test_a_level_waits_for_the_texts_so_no_meter_is_named_after_its_key() -> None:
    on_level = BAR[BAR.index("function onLevel") :].split("meterFor")[0]
    assert 'if (phase !== "recording" || !i18nReady) return;' in on_level
