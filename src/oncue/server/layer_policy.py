"""The Live coach layer's enable checks, in one place (plan een-server, 1.6).

``LayerPolicy.check`` runs the checks in a fixed order and stops at the first refusal: setup,
model, offered layer (prompt starts), licence (asked again, right before the attach), privacy
ceiling. A check that cannot answer is a refusal, never a pass. The missing-stream warning
(check 6) belongs to the attach itself: it is a warning, never a refusal.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

from oncue.auth.feature_policy import (
    FEATURE_AUTOSTART,
    FEATURE_LIVE_COACHING,
    FEATURE_SCRIPT_TRACKING,
    FeaturePolicy,
)
from oncue.websocket.hub_core import required_features_for_config

logger = logging.getLogger(__name__)

ASSIST_LAYER = "notes_plus_assist"
LIVE_COACH_NOT_INSTALLED = "live_coach_not_installed"
Source = Literal["prompt", "manual", "start_call"]


@dataclass(frozen=True)
class Ok:
    #: The licensed features this layer uses; written to ``coach_layer_on``.
    features: tuple[str, ...] = ()


@dataclass(frozen=True)
class Refused:
    reason: str


@dataclass(frozen=True)
class PromptState:
    """The open autostart prompt a start came from."""

    offered_layers: tuple[str, ...]
    #: Resolves the prompt as expired; called when the licence lapsed after it was offered.
    expire: Callable[[], None]


class LayerPolicy:
    def __init__(
        self,
        *,
        setup_complete: Callable[[], bool],
        model_ready: Callable[[], bool],
        feature_policy: Callable[[], FeaturePolicy],
        enforce_ceiling: Callable[[dict[str, Any]], None],
        live_coach_installed: bool = True,
    ) -> None:
        # False without the detector extra: the assistant layer is neither offered nor started.
        self._live_coach_installed = live_coach_installed
        self._setup_complete = setup_complete
        self._model_ready = model_ready
        self._feature_policy = feature_policy
        self._enforce_ceiling = enforce_ceiling

    def offered_layers(self) -> tuple[str, ...]:
        """What an autostart prompt may offer: notes always, the assistant only with ``system.autostart``
        and an installed Live coach."""
        if not self._live_coach_installed:
            return ("notes",)
        try:
            if self._feature_policy().allows(FEATURE_AUTOSTART) is True:
                return ("notes", ASSIST_LAYER)
        except Exception:  # vnx-silent-except: no licence answer offers notes only, logged here
            logger.exception("Could not read the licence for the offered layers")
        return ("notes",)

    def check(
        self, *, session_id: str, source: Source, layer: str, config: dict[str, Any], prompt: PromptState | None
    ) -> Ok | Refused:
        if layer == ASSIST_LAYER and not self._live_coach_installed:
            return Refused(LIVE_COACH_NOT_INSTALLED)
        if self._answers(self._setup_complete) is not True:
            return Refused("setup_incomplete")
        if self._answers(self._model_ready) is not True:
            return Refused("model_downloading")
        if source == "prompt" and (prompt is None or layer not in prompt.offered_layers):
            return Refused("layer_not_offered")
        required = self._required_features(source, layer, config)
        try:
            policy = self._feature_policy()
            lapsed = [feature for feature in required if policy.allows(feature) is not True]
        except Exception:  # vnx-silent-except: an unanswerable licence is a refusal, logged below
            logger.exception("Live coach licence check failed for session %s", session_id)
            lapsed = ["unknown"]
        if lapsed:
            try:
                if source == "prompt" and prompt is not None:
                    prompt.expire()
            except Exception:  # vnx-silent-except: the refusal is still returned and recorded; logged here
                logger.exception("Could not expire the autostart prompt for session %s", session_id)
            return Refused("entitlement_lapsed")
        try:
            self._enforce_ceiling(config)
        except Exception as exc:  # vnx-silent-except: the refusal carries the reason; the cause is logged
            logger.warning("Live coach refused by the privacy ceiling for session %s: %s", session_id, exc)
            return Refused("privacy_ceiling")
        return Ok(tuple(required))

    @staticmethod
    def _answers(question: Callable[[], bool]) -> bool | None:
        try:
            return question()
        except Exception:  # vnx-silent-except: no answer counts as a refusal, logged here
            logger.exception("Live coach enable check could not answer")
            return None

    @staticmethod
    def _required_features(source: Source, layer: str, config: dict[str, Any]) -> list[str]:
        required = {FEATURE_LIVE_COACHING, *required_features_for_config(config)}
        if source == "prompt" and layer == ASSIST_LAYER:
            required.add(FEATURE_AUTOSTART)
        modules = config.get("modules")
        if isinstance(modules, dict) and modules.get("script_tracking") is True:
            required.add(FEATURE_SCRIPT_TRACKING)
        return sorted(required)
