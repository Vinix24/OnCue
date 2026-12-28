from __future__ import annotations

import copy
import logging
from pathlib import Path
from typing import Any

import pytest
import yaml

from oncue.core.config import DetectorConfig, WebSocketConfig
from oncue.modules.detector import __main__ as detector_main
from oncue.modules.detector.debouncer import PainPointDebouncer
from oncue.modules.detector.objection_detector import ObjectionDetector
from oncue.modules.detector.phase_gate import (
    KIND_BUYING_SIGNAL,
    KIND_OBJECTION,
    KIND_PAIN_POINT,
    REASON_FOLLOWUP,
    REASON_OPENING,
    REASON_SCHEDULING,
    REASON_UNKNOWN_CATEGORY,
    PhaseGate,
)
from oncue.modules.detector.pipeline import DetectionPipeline
from oncue.modules.detector.router import RouteMatch
from oncue.modules.detector.window_classifier import WindowDetection

PHASES = Path(__file__).resolve().parent.parent / "config" / "phases.yaml"
BUY, OBJ, PAIN = KIND_BUYING_SIGNAL, KIND_OBJECTION, KIND_PAIN_POINT
START = 1_000_000
EARLY = START + 20_000
LATE = START + 600_000  # ten minutes in: past the opening
SCHEDULING = [
    "Thursday I would like",
    "In the morning",
    "How about 3pm",
    "Donderdag komt me goed uit",
    "Volgende week is prima",
]


def _settings() -> dict[str, Any]:
    return copy.deepcopy(yaml.safe_load(PHASES.read_text(encoding="utf-8"))["detection_gating"])


def _gate(settings: dict[str, Any] | None = None) -> PhaseGate:
    gate = PhaseGate(settings or _settings(), enabled=True)
    gate.note_utterance("Hello, thanks for having me", START)
    return gate


def _check(gate: PhaseGate, kind: str, category: str, text: str, at: int = LATE, score: float = 0.7) -> str | None:
    return gate.check(kind=kind, category=category, confidence=score, text=text, timestamp_ms=at)


@pytest.mark.parametrize("text", SCHEDULING)
def test_scheduling_blocks_timing_authority_and_buying_signal_but_not_pain_points(text: str) -> None:
    gate = _gate()
    assert _check(gate, OBJ, "timing", text) == REASON_SCHEDULING
    assert _check(gate, OBJ, "autoriteit", text) == REASON_SCHEDULING
    assert _check(gate, BUY, "koopsignaal", text, score=0.95) == REASON_SCHEDULING
    assert gate.counts[REASON_SCHEDULING] == 3
    assert _check(gate, PAIN, "quote_process", text) is None
    assert _check(gate, OBJ, "price", text) is None
    assert _check(gate, BUY, "koopsignaal", "What does a rollout cost") is None


def test_short_reply_after_scheduling_is_blocked_but_a_long_one_is_not() -> None:
    gate = _gate()
    gate.note_utterance("Would Thursday or Friday work", LATE)
    assert _check(gate, OBJ, "timing", "Neither", LATE + 5_000) == REASON_FOLLOWUP
    assert _check(gate, OBJ, "timing", "We are not ready before the audit is done", LATE + 6_000) is None
    assert _check(gate, OBJ, "timing", "Neither", LATE + 60_000) is None


def test_opening_passes_high_confidence_and_dampens_low_confidence() -> None:
    gate = _gate()
    assert _check(gate, PAIN, "quote_process", "Quotes take us days", EARLY, 0.9) is None
    assert _check(gate, BUY, "gap-behoefte", "Tea in the basement", EARLY, 0.59) == REASON_OPENING
    assert _check(gate, PAIN, "capacity", "We are short on people", LATE, 0.59) is None
    assert gate.counts[REASON_OPENING] == 1


def test_config_values_change_the_behaviour() -> None:
    cases = [
        (lambda s: s["opening"].update(min_confidence=0.95), (PAIN, "x", "text", EARLY, 0.9), REASON_OPENING),
        (lambda s: s["opening"].update(seconds=5), (PAIN, "x", "text", EARLY, 0.59), None),
        (lambda s: s["scheduling"].update(patterns={"en": ["\\bzzz\\b"]}), (OBJ, "timing", "In the morning"), None),
        (lambda s: s["scheduling"].update(blocked_kinds=[]), (BUY, "koopsignaal", "In the morning"), None),
    ]
    for mutate, args, expected in cases:
        settings = _settings()
        mutate(settings)
        assert _check(_gate(settings), *args) == expected


def test_disabled_gate_and_env_override(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _check(PhaseGate(_settings(), enabled=False), OBJ, "timing", "In the morning", score=0.3) is None
    monkeypatch.setenv("PHASE_GATING", "false")
    assert PhaseGate.from_config(PHASES).enabled is False


def test_missing_or_malformed_settings_raise(tmp_path: Path) -> None:
    mutations = [
        lambda s: s.pop("opening"),
        lambda s: s.pop("scheduling"),
        lambda s: s["opening"].update(seconds="soon"),
        lambda s: s["opening"].update(min_confidence=None),
        lambda s: s["scheduling"].update(blocked_kinds="buying_signal"),
        lambda s: s["scheduling"].update(patterns={}),
    ]
    for mutate in mutations:
        settings = _settings()
        mutate(settings)
        with pytest.raises(ValueError):
            PhaseGate(settings)
    (tmp_path / "phases.yaml").write_text("phases: {}\n", encoding="utf-8")
    with pytest.raises(ValueError):
        PhaseGate.from_config(tmp_path / "phases.yaml")


def test_suppression_is_logged_at_debug_with_id_reason_and_score(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.DEBUG, logger="oncue.modules.detector.phase_gate"):
        _check(_gate(), OBJ, "timing", "In the morning", LATE + 7, 0.66)
    message = caplog.records[-1].getMessage()
    assert f"utterance_id={LATE + 7}" in message and "reason=scheduling" in message and "score=0.660" in message


class _Router:
    """Fixed match; also stands in for the objection router."""

    _opportunity_categories = frozenset({"koopsignaal"})

    def __init__(self, category: str, score: float) -> None:
        self.match = RouteMatch(category, score, "high" if score >= 0.85 else "uncertain")

    def classify(self, text: str) -> RouteMatch:
        return self.match

    async def classify_async(self, text: str) -> RouteMatch:
        return self.match


class _NoLLM:
    provider = model = "none"

    def confirm(self, text: str) -> None:
        raise AssertionError("the phase gate must not call an LLM")

    confirm_async = confirm


def _pipeline(score: float) -> tuple[DetectionPipeline, PhaseGate]:
    gate = _gate()
    pipeline = DetectionPipeline(
        DetectorConfig(llm_provider="none"),
        router=_Router("capacity", score),  # type: ignore[arg-type]
        llm_client=_NoLLM(),  # type: ignore[arg-type]
        debouncer=PainPointDebouncer(45),
        phase_gate=gate,
    )
    return pipeline, gate


@pytest.mark.asyncio
async def test_pipeline_drops_a_low_confidence_opening_match_without_starting_the_debounce() -> None:
    pipeline, gate = _pipeline(0.59)
    assert await pipeline.aprocess("tea in the basement", "prospect", timestamp_ms=EARLY) is None
    assert gate.counts[REASON_OPENING] == 1
    assert pipeline.debouncer.should_trigger("capacity")
    assert pipeline.process("tea in the basement", "prospect", timestamp_ms=EARLY) is None


@pytest.mark.asyncio
async def test_pipeline_keeps_a_high_confidence_match_in_the_opening_and_in_scheduling_talk() -> None:
    pipeline, _ = _pipeline(0.92)
    assert await pipeline.aprocess("we are short on people", "prospect", timestamp_ms=EARLY) is not None
    pipeline, _ = _pipeline(0.92)
    assert await pipeline.aprocess("Thursday we are short", "prospect", timestamp_ms=LATE) is not None


class _Socket:
    def __init__(self) -> None:
        self.sent: list[str] = []

    async def send(self, data: str) -> None:
        self.sent.append(data)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("category", "text", "emitted"),
    [
        ("timing", "Thursday I would like", False),
        ("autoriteit", "In the morning", False),
        ("koopsignaal", "Volgende week dinsdag", False),
        ("timing", "We cannot start before the audit", True),
    ],
)
async def test_objection_detector_blocks_scheduling_talk_only(category: str, text: str, emitted: bool) -> None:
    detector = ObjectionDetector(
        DetectorConfig(enable_objection_detection=True),
        WebSocketConfig(),
        router=_Router(category, 0.66),  # type: ignore[arg-type]
        debouncer=PainPointDebouncer(45),
        phase_gate=_gate(),
    )
    sock = _Socket()
    detector._ws = detector._ws_buying_signals = sock  # type: ignore[assignment]
    assert (await detector.process_transcript(text, "prospect", LATE) is not None) is emitted
    assert len(sock.sent) == int(emitted)


# ---------------------------------------------------------------------------
# Window (cloud LLM) path: same phase gate, no second rule set
# ---------------------------------------------------------------------------


class _WindowInjector:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def handle_window_detection(self, **kwargs: Any) -> None:
        self.calls.append(kwargs)


def _window(
    category: str = "pain_point",
    subcategory: str | None = "offerteproces",
    confidence: float = 0.9,
    quote: str = "we verliezen offertes",
) -> WindowDetection:
    return WindowDetection(
        category=category,  # type: ignore[arg-type]
        subcategory=subcategory,
        confidence=confidence,
        evidence_quote=quote,
        reasoning="test",
    )


async def _dispatch_window(detection: WindowDetection, at: int, gate: PhaseGate | None) -> tuple[bool, _WindowInjector]:
    injector = _WindowInjector()
    handled = await detector_main._dispatch_window_detection(
        detection,
        at,
        injector,  # type: ignore[arg-type]
        WebSocketConfig(),
        DetectorConfig(),
        {},
        phase_gate=gate,
    )
    return handled, injector


def test_check_category_applies_the_same_rules_as_check() -> None:
    gate = _gate()
    assert (
        gate.check_category(
            category="pain_point", subcategory="capacity", confidence=0.59, text="x", timestamp_ms=EARLY
        )
        == REASON_OPENING
    )
    assert (
        gate.check_category(
            category="buying_signal",
            subcategory="koopsignaal",
            confidence=0.95,
            text="Volgende week dinsdag",
            timestamp_ms=LATE,
        )
        == REASON_SCHEDULING
    )
    assert (
        gate.check_category(
            category="objection", subcategory="timing", confidence=0.95, text="In the morning", timestamp_ms=LATE
        )
        == REASON_SCHEDULING
    )
    assert (
        gate.check_category(category="pain_point", subcategory="capacity", confidence=0.9, text="x", timestamp_ms=EARLY)
        is None
    )


def test_check_category_suppresses_an_unknown_category_fail_closed() -> None:
    gate = _gate()
    assert (
        gate.check_category(category="mystery", subcategory=None, confidence=0.99, text="x", timestamp_ms=LATE)
        == REASON_UNKNOWN_CATEGORY
    )
    assert gate.counts[REASON_UNKNOWN_CATEGORY] == 1


@pytest.mark.asyncio
async def test_window_pain_point_in_opening_low_confidence_is_suppressed_like_a_pipeline_match() -> None:
    gate = _gate()
    handled, injector = await _dispatch_window(_window(confidence=0.59), EARLY, gate)
    assert handled is False
    assert injector.calls == []
    assert gate.counts[REASON_OPENING] == 1


@pytest.mark.asyncio
async def test_window_pain_point_in_opening_high_confidence_passes() -> None:
    gate = _gate()
    handled, injector = await _dispatch_window(_window(confidence=0.92), EARLY, gate)
    assert handled is True
    assert len(injector.calls) == 1
    assert gate.counts[REASON_OPENING] == 0


@pytest.mark.asyncio
async def test_window_pain_point_outside_opening_with_low_confidence_passes() -> None:
    gate = _gate()
    handled, injector = await _dispatch_window(_window(confidence=0.59), LATE, gate)
    assert handled is True
    assert len(injector.calls) == 1
    assert gate.counts[REASON_OPENING] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("category", "subcategory"),
    [("buying_signal", "koopsignaal"), ("objection", "timing"), ("objection", "autoriteit")],
)
async def test_window_detection_is_blocked_by_scheduling_talk(category: str, subcategory: str) -> None:
    gate = _gate()
    handled, _ = await _dispatch_window(
        _window(category=category, subcategory=subcategory, confidence=0.95, quote="Volgende week dinsdag"),
        LATE,
        gate,
    )
    assert handled is False
    assert gate.counts[REASON_SCHEDULING] == 1


@pytest.mark.asyncio
async def test_window_detection_without_a_gate_is_dispatched_unchanged() -> None:
    injector = _WindowInjector()
    handled = await detector_main._dispatch_window_detection(
        _window(confidence=0.1),
        LATE,
        injector,
        WebSocketConfig(),
        DetectorConfig(),
        {},  # type: ignore[arg-type]
    )
    assert handled is True
    assert len(injector.calls) == 1
