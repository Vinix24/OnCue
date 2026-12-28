"""Request headers for calls to OnCue's own services.

Cloudflare rejects Python's default ``Python-urllib/<version>`` agent with HTTP
403 (error 1010), so requests identify as ``OnCue/<version>``.
"""

from __future__ import annotations

from oncue import __version__


def user_agent(version: str | None = None) -> str:
    """``OnCue/<version>``, defaulting to the installed version."""
    return f"OnCue/{version or __version__}"


def service_headers(content_type: str | None = None) -> dict[str, str]:
    """The OnCue user agent plus the ``Content-Type`` the caller needs."""
    headers = {"User-Agent": user_agent()}
    if content_type is not None:
        headers["Content-Type"] = content_type
    return headers
