"""Deterministic phase gating of detections (no LLM), driven by ``detection_gating`` in config/phases.yaml.

* opening: while the call is younger than ``opening.seconds``, a detection below
  ``opening.min_confidence`` is dampened; a confident one always passes.
* scheduling: scheduling language (weekday, part of the day, clock time, "next week",
  English and Dutch) cannot produce a buying signal or a timing/authority objection,
  whatever the confidence; a short reply right after it is blocked the same way.

Every detection source ends in the same :meth:`PhaseGate.check`: the router pipeline
passes ``KIND_PAIN_POINT``, the objection detector passes ``KIND_OBJECTION`` or
``KIND_BUYING_SIGNAL``, and the cloud window classifier passes its detection category
through :meth:`PhaseGate.check_category`. The rules live here only, so the free
(embedding) path and the cloud (LLM) path are gated identically.

Every suppression is logged at debug level (utterance id, reason, score) and counted.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from oncue.core.config import env_bool, load_yaml
from oncue.core.paths import resolve_app_resource

logger = logging.getLogger(__name__)

REASON_OPENING = "opening_low_confidence"
REASON_SCHEDULING = "scheduling"
REASON_FOLLOWUP = "scheduling_followup"
REASON_UNKNOWN_CATEGORY = "unknown_category"

KIND_PAIN_POINT = "pain_point"
KIND_OBJECTION = "objection"
KIND_BUYING_SIGNAL = "buying_signal"
KIND_DOUBT = "doubt"

# The kinds the gate can decide on. A WindowDetection reports its category with
# the same four names; anything else is suppressed rather than let through.
_KNOWN_KINDS = frozenset({KIND_PAIN_POINT, KIND_OBJECTION, KIND_BUYING_SIGNAL, KIND_DOUBT})


def _section(data: Mapping[str, Any], key: str) -> Mapping[str, Any]:
    value = data.get(key)
    if not isinstance(value, Mapping):
        raise ValueError(f"detection_gating.{key} must be a mapping")
    return value


def _number(section: Mapping[str, Any], key: str) -> float:
    value = section.get(key)
    if isinstance(value, bool) or not isinstance(value, int | float) or value < 0:
        raise ValueError(f"detection_gating {key} must be a non-negative number")
    return float(value)


def _strings(section: Mapping[str, Any], key: str) -> list[str]:
    value = section.get(key)
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ValueError(f"detection_gating {key} must be a list of strings")
    return value


class PhaseGate:
    """Decides, per detection, whether the phase of the call allows it.

    Used from the detector event loop only (one thread), so counters need no lock."""

    def __init__(self, settings: Mapping[str, Any], *, enabled: bool | None = None) -> None:
        self.enabled = bool(settings.get("enabled", True)) if enabled is None else enabled
        opening = _section(settings, "opening")
        scheduling = _section(settings, "scheduling")
        self._opening_ms = _number(opening, "seconds") * 1000
        self._opening_min_confidence = _number(opening, "min_confidence")
        self._blocked_kinds = frozenset(k.lower() for k in _strings(scheduling, "blocked_kinds"))
        self._blocked_categories = frozenset(c.lower() for c in _strings(scheduling, "blocked_categories"))
        self._followup_ms = _number(scheduling, "followup_seconds") * 1000
        self._followup_max_words = int(_number(scheduling, "followup_max_words"))
        patterns = _section(scheduling, "patterns")
        self._patterns = [
            re.compile(pattern, re.IGNORECASE) for language in patterns for pattern in _strings(patterns, language)
        ]
        if not self._patterns:
            raise ValueError("detection_gating.scheduling.patterns has no pattern")
        self._call_start_ms: int | None = None
        self._last_scheduling_ms: int | None = None
        self.counts: dict[str, int] = {
            REASON_OPENING: 0,
            REASON_SCHEDULING: 0,
            REASON_FOLLOWUP: 0,
            REASON_UNKNOWN_CATEGORY: 0,
        }

    @classmethod
    def from_config(cls, path: str | Path | None = None) -> PhaseGate:
        """Load the gate from ``config/phases.yaml``; a missing block or a bad value raises."""
        data = load_yaml(path or resolve_app_resource("config/phases.yaml"))
        settings = data.get("detection_gating")
        if not isinstance(settings, Mapping):
            raise ValueError("phases config has no detection_gating mapping")
        return cls(settings, enabled=env_bool("PHASE_GATING", None))

    def is_scheduling(self, text: str) -> bool:
        return any(pattern.search(text) for pattern in self._patterns)

    def note_utterance(self, text: str, timestamp_ms: int) -> None:
        """Record one transcript chunk (either speaker): call start and scheduling talk."""
        if self._call_start_ms is None:
            self._call_start_ms = timestamp_ms
        if self.is_scheduling(text):
            self._last_scheduling_ms = timestamp_ms

    def check(
        self,
        *,
        kind: str,
        category: str,
        confidence: float,
        text: str,
        timestamp_ms: int | None,
    ) -> str | None:
        """Return the suppression reason, or None. Without ``timestamp_ms`` only the content rule runs."""
        if not self.enabled:
            return None
        reason = self._reason(kind, category, confidence, text, timestamp_ms)
        if reason is None:
            return None
        return self._record(reason, kind, category, confidence, text, timestamp_ms)

    def check_category(
        self,
        *,
        category: str,
        subcategory: str | None,
        confidence: float,
        text: str,
        timestamp_ms: int | None,
    ) -> str | None:
        """Gate a detection named by its ``WindowDetection`` category.

        The cloud window classifier reports the same four names as the gate's
        kinds, so this maps the category once and delegates to :meth:`check` --
        the rules are not duplicated for the LLM path. An unknown category is
        suppressed (fail closed): a detection whose kind the gate cannot name
        must not reach the screen.
        """
        kind = category.lower()
        if kind not in _KNOWN_KINDS:
            return self._record(
                REASON_UNKNOWN_CATEGORY,
                kind,
                subcategory or "",
                confidence,
                text,
                timestamp_ms,
            )
        return self.check(
            kind=kind,
            category=subcategory or kind,
            confidence=confidence,
            text=text,
            timestamp_ms=timestamp_ms,
        )

    def _record(
        self,
        reason: str,
        kind: str,
        category: str,
        confidence: float,
        text: str,
        timestamp_ms: int | None,
    ) -> str:
        self.counts[reason] += 1
        logger.debug(
            "Phase gate suppressed: utterance_id=%s reason=%s score=%.3f kind=%s category=%s text=%r",
            timestamp_ms,
            reason,
            confidence,
            kind,
            category,
            text[:120],
        )
        return reason

    def _blocked_by_schedule(self, kind: str, category: str) -> bool:
        return kind.lower() in self._blocked_kinds or category.lower() in self._blocked_categories

    def _reason(self, kind: str, category: str, confidence: float, text: str, timestamp_ms: int | None) -> str | None:
        if self._blocked_by_schedule(kind, category):
            if self.is_scheduling(text):
                return REASON_SCHEDULING
            last = self._last_scheduling_ms
            if (
                timestamp_ms is not None
                and last is not None
                and 0 < timestamp_ms - last <= self._followup_ms
                and len(text.split()) <= self._followup_max_words
            ):
                return REASON_FOLLOWUP
        start = self._call_start_ms
        if (
            timestamp_ms is not None
            and start is not None
            and timestamp_ms - start < self._opening_ms
            and confidence < self._opening_min_confidence
        ):
            return REASON_OPENING
        return None
