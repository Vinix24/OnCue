"""Enforce a client's ``klant.yaml`` privacy ceiling against the configured LLM provider.

Part of "klantmap-als-eenheid" D2. ``klant.yaml`` (D1, ``core/klant_config.py``) lets a
client folder declare a ``privacy`` ceiling: ``local``, ``tenant`` or ``public``. This
module is the gate -- it rejects a start-call before any capture starts if a provider
does not meet that ceiling. llm-routering-per-taak (``core/llm_routing.py``) applies the
same ``enforce_privacy`` to every task the resolver hands out, at resolve time and again
on every call (``LLMClient``).

The ceiling is a ranking, not an equality check: ``local`` is the strictest (only Ollama
on loopback satisfies it), ``tenant`` accepts ``local`` or ``tenant`` providers, and
``public`` (or no ``klant.yaml`` privacy set at all) accepts anything. The tier
classification itself is NOT re-derived here -- it comes from
``outbound_policy.tier_of()``, the same function ``PII_REDACTION``'s ``cloud_only`` mode
uses, so the privacy-poort and the PII policy can never disagree about what counts as
local, tenant or public.

The ceiling also covers the transcription backend (``enforce_transcription_privacy``,
lane ``"transcriptie"``): audio is classified by ``outbound_policy.transcription_tier_of``
and ranked against the same ceiling.
"""

from __future__ import annotations

from oncue.core.outbound_policy import tier_of, transcription_tier_of

_TIER_RANK: dict[str, int] = {"local": 0, "tenant": 1, "public": 2}

#: The three privacy profiles a conversation can carry, strictest first.
PRIVACY_PROFILES: tuple[str, ...] = tuple(_TIER_RANK)

#: Lane name for the transcription backend in a refusal message.
TRANSCRIPTION_LANE = "transcriptie"


class PrivacyGateError(ValueError):
    """Raised when a client's ``klant.yaml`` privacy ceiling rejects the configured provider.

    A ``ValueError`` subclass, like ``KlantConfigError`` -- the HTTP layer
    (``hub_api.start_call_api``) already maps any ``ValueError`` from
    ``extract_start_call_config`` to a 400, so this needs no separate handler.
    """


def validate_privacy(privacy: object) -> str | None:
    """Return ``privacy`` normalized, or raise ``PrivacyGateError`` for an unknown profile.

    ``None`` means "no ceiling" and passes through. Anything that is not one of
    ``PRIVACY_PROFILES`` is refused rather than treated as "no ceiling": an unknown
    profile must never silently lift the plafond.
    """
    if privacy is None:
        return None
    if not isinstance(privacy, str) or privacy.strip().lower() not in _TIER_RANK:
        raise PrivacyGateError(
            f"onbekend privacy-profiel {privacy!r}; kies uit {list(PRIVACY_PROFILES)}"
        )
    return privacy.strip().lower()


def privacy_allows(privacy: str | None, provider: str, tier: str | None = None) -> bool:
    """Does ``provider`` satisfy the ``privacy`` ceiling?

    ``privacy=None`` (no ``klant.yaml``, or a ``klant.yaml`` without an explicit
    ``privacy`` field) always allows -- there is no ceiling to enforce.
    ``provider="none"`` (a task switched off: ``LLMClient`` builds no client and sends
    nothing) also always allows. An empty provider does not: it is unconfigured, not off,
    and ``tier_of("")`` is ``public``. ``tier`` (an AI service's) replaces the provider-name tier.
    """
    if privacy is None:
        return True
    if (provider or "").strip().lower() == "none":
        return True
    return _TIER_RANK[tier or tier_of(provider)] <= _TIER_RANK[validate_privacy(privacy)]


def enforce_privacy(
    privacy: str | None, provider: str, *, client_slug: str | None, lane: str | None = None,
    tier: str | None = None, service_label: str | None = None,
) -> None:
    """Raise ``PrivacyGateError`` when ``provider`` does not satisfy ``privacy``.

    ``client_slug`` is only used to name the offending client in the error message.
    ``lane`` names which text-receiving lane this ``provider`` belongs to (e.g.
    ``"detector"`` or ``"insight"``) so a caller checking more than one lane's provider
    against the same ceiling (``hub_core._apply_klant_config`` checks both) gets an error
    message that says which one crossed the ceiling. Omitted, the message is unchanged
    from before multi-lane checking existed. ``tier`` and ``service_label`` (an AI service's)
    replace the provider-name tier and name the label in the message.
    """
    if privacy_allows(privacy, provider, tier):
        return
    shown = f"{provider} ({service_label})" if service_label else provider
    raise _refusal(privacy, shown, tier or tier_of(provider), client_slug=client_slug, lane=lane)


def _refusal(
    privacy: str | None, provider: str, tier: str, *, client_slug: str | None, lane: str | None
) -> PrivacyGateError:
    lane_suffix = f" ({lane}-lane)" if lane else ""
    subject = f"klant '{client_slug}'" if client_slug else "dit gesprek"
    return PrivacyGateError(
        f"{subject} vereist privacy={privacy!r}, maar de geconfigureerde "
        f"provider {provider!r}{lane_suffix} is {tier!r} -- geweigerd, er gaat niets naar deze provider"
    )


def enforce_transcription_privacy(
    privacy: str | None,
    backend: str,
    whisper_cpp_server_host: str | None,
    *,
    client_slug: str | None,
    lane: str = TRANSCRIPTION_LANE,
) -> None:
    """Raise ``PrivacyGateError`` when the transcription ``backend`` does not satisfy ``privacy``.

    Same ranking and message shape as ``enforce_privacy``, with the tier from
    ``transcription_tier_of`` (the backend name plus, for whisper.cpp, its server host).
    ``privacy=None`` allows everything: there is no ceiling to enforce. The error names the
    ``"transcriptie"`` lane and the audio destination.
    """
    if privacy is None:
        return
    tier = transcription_tier_of(backend, whisper_cpp_server_host)
    if _TIER_RANK[tier] <= _TIER_RANK[validate_privacy(privacy)]:
        return
    label = (backend or "").strip() or "(leeg)"
    if (backend or "").strip().lower() in {"whisper.cpp", "whisper_cpp"}:
        label = f"{label} op host {(whisper_cpp_server_host or '').strip() or '(leeg)'}"
    raise _refusal(privacy, label, tier, client_slug=client_slug, lane=lane)
