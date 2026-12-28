"""Lightweight i18n message-catalog resolution.

User-facing strings live in per-language YAML catalogs under ``config/i18n``
(``nl.yaml``, ``en.yaml``, ...). ``t()`` resolves a dotted message key against
the configured language and falls back to the default language (``en``) when a
language catalog or an individual key is missing, so a partial translation can
never crash a call. ``nl`` is a fully-supported first-class toggle via the
``LANGUAGE`` env var -- English is the default and the fallback.

The configured language is read from the ``LANGUAGE`` environment variable
(see ``I18nConfig`` in ``oncue.core.config`` for the documented config
surface). This module is deliberately self-contained -- it depends only on
``paths`` and ``yaml``, never on ``config``, so it can be imported from anywhere
in the config/routing graph without an import cycle.

Loaded catalogs are cached per language. Tests can point the loader at a
throwaway directory with ``set_catalog_dir()`` and reset shared state with
``clear_cache()``.
"""

from __future__ import annotations

import contextlib
import logging
import os
import re
from collections.abc import Iterator
from functools import cache
from pathlib import Path

import yaml

from oncue.core.paths import resolve_app_resource

logger = logging.getLogger(__name__)

#: Environment variable holding the configured product/UI language.
LANGUAGE_ENV_VAR = "LANGUAGE"
#: Default and fallback language. Every other catalog resolves against this one.
DEFAULT_LANGUAGE = "en"
#: Catalog directory, relative to the app-support base (repo root in dev).
CATALOG_DIRNAME = "config/i18n"
#: Neutral speaker labels per language, ``(self, prospect)``: the microphone and everything
#: else. The one definition behind the report, its prompt and the notetaker transcript.
NEUTRAL_SPEAKER_LABELS: dict[str, tuple[str, str]] = {
    "nl": ("Ik", "Gesprekspartner"),
    "en": ("Me", "Other"),
}

_CACHE: dict[str, dict[str, object]] = {}
_CATALOG_DIR_OVERRIDE: Path | None = None


def set_catalog_dir(path: str | Path | None) -> None:
    """Override the catalog directory and clear the cache.

    Primarily for tests: point the loader at a directory of seeded catalog
    files. Pass ``None`` to restore the default ``config/i18n`` location.
    """
    global _CATALOG_DIR_OVERRIDE
    _CATALOG_DIR_OVERRIDE = Path(path) if path is not None else None
    clear_cache()


@contextlib.contextmanager
def catalog_dir(path: str | Path | None) -> Iterator[None]:
    """Use ``path`` as the catalog directory inside the block, then restore the previous override.

    The cache is cleared on entry and again on exit, so neither side sees catalogs
    loaded from the other directory. The previous override (possibly ``None``) is
    restored even when the block raises.
    """
    previous = _CATALOG_DIR_OVERRIDE
    set_catalog_dir(path)
    try:
        yield
    finally:
        set_catalog_dir(previous)


def clear_cache() -> None:
    """Drop all cached catalogs. Call after mutating catalog files in tests."""
    _CACHE.clear()


def _catalog_dir() -> Path:
    if _CATALOG_DIR_OVERRIDE is not None:
        return _CATALOG_DIR_OVERRIDE
    # Read-only product strings: always from the app itself, never from a seeded app-support copy.
    return resolve_app_resource(CATALOG_DIRNAME)


def _normalize(language: str | None) -> str:
    if not language:
        return DEFAULT_LANGUAGE
    normalized = language.strip().lower()
    return normalized or DEFAULT_LANGUAGE


def configured_language() -> str:
    """Return the configured language from the ``LANGUAGE`` env var (default ``en``)."""
    return _normalize(os.getenv(LANGUAGE_ENV_VAR, DEFAULT_LANGUAGE))


def load_catalog(language: str) -> dict[str, object]:
    """Load and cache the catalog for ``language``.

    A missing or malformed catalog resolves to an empty mapping (cached) so the
    caller degrades to the fallback language instead of raising.
    """
    lang = _normalize(language)
    cached = _CACHE.get(lang)
    if cached is not None:
        return cached

    path = _catalog_dir() / f"{lang}.yaml"
    data: dict[str, object] = {}
    if path.exists():
        try:
            loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
        except (OSError, yaml.YAMLError) as exc:
            logger.warning("i18n: could not load catalog %s (%s); using fallback", path, exc)
            loaded = None
        if isinstance(loaded, dict):
            data = loaded
        elif loaded is not None:
            logger.warning("i18n: catalog %s is not a mapping; using fallback", path)

    _CACHE[lang] = data
    return data


def _resolve(key: str, language: str) -> str | None:
    node: object = load_catalog(language)
    for part in key.split("."):
        if not isinstance(node, dict) or part not in node:
            return None
        node = node[part]
    return node if isinstance(node, str) else None


def t(key: str, *, lang: str | None = None, **kwargs: object) -> str:
    """Resolve ``key`` to a string for the configured (or given) language.

    Resolution order: the requested language, then the default language
    (``en``), then the key itself as a last-resort visible fallback. When
    keyword arguments are supplied they are applied with ``str.format`` for
    simple ``{name}`` interpolation; a malformed template degrades to the raw
    string rather than raising.
    """
    language = _normalize(lang if lang is not None else configured_language())

    value = _resolve(key, language)
    if value is None and language != DEFAULT_LANGUAGE:
        value = _resolve(key, DEFAULT_LANGUAGE)
    if value is None:
        logger.warning("i18n: missing message key %r (lang=%s)", key, language)
        return key

    if kwargs:
        try:
            return value.format(**kwargs)
        except (KeyError, IndexError, ValueError) as exc:
            logger.warning("i18n: interpolation failed for key %r (%s)", key, exc)
    return value


@cache
def supported_languages() -> dict[str, dict[str, object]]:
    """Discover paired catalogs once per process; English is required."""
    return discover_languages(_catalog_dir(), resolve_app_resource("dashboard/i18n"))


def discover_languages(yaml_dir: Path, json_dir: Path) -> dict[str, dict[str, object]]:
    """List paired catalogs, warning on unusable optional ones; English must be usable."""
    languages = {}
    for path in sorted(yaml_dir.glob("*.yaml")):
        code = path.stem
        if not re.fullmatch(r"[a-z]{2,3}", code) or not (json_dir / f"{code}.json").is_file():
            continue
        try:
            catalog = yaml.safe_load(path.read_text(encoding="utf-8"))
            if not isinstance(catalog, dict):
                raise ValueError("catalog is not a mapping")
            settings = catalog.get("settings")
            name = settings.get("language_native") if isinstance(settings, dict) else None
            if not isinstance(name, str) or not name.strip():
                raise ValueError("missing or unusable settings.language_native")
        except (OSError, ValueError, yaml.YAMLError) as exc:
            if code == DEFAULT_LANGUAGE:
                raise ValueError(f"Invalid English catalog {path}: {exc}") from exc
            logger.warning("i18n: skipping catalog %s (%s)", path, exc)
            continue
        meta = catalog.get("meta")
        languages[code] = {
            "code": code,
            "native_name": name,
            "beta": isinstance(meta, dict) and meta.get("beta") is True,
        }
    if DEFAULT_LANGUAGE not in languages:
        raise ValueError("English catalogs are required")
    return languages


def language_config() -> dict[str, object]:
    return {
        "language": configured_language(),
        "supported_languages": list(supported_languages().values()),
        "language_selected": os.getenv("LANGUAGE_SOURCE") == "user",
        # Only a user-sourced choice shows; an app-sourced value means "Detect automatically".
        "call_language": (os.getenv("CALL_LANGUAGE") or "") if os.getenv("CALL_LANGUAGE_SOURCE") == "user" else "",
    }
