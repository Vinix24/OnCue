"""Fetch the user's private ICS calendar link (Windows); the link is a secret and never appears in output."""

from __future__ import annotations

import asyncio
import logging
import os
import sys
from collections.abc import Callable
from urllib.parse import urljoin, urlsplit

import aiohttp

from oncue.core.config import calendar_context_enabled

logger = logging.getLogger(__name__)

ENV_KEY = "CALENDAR_ICS_URL"
MAX_REDIRECTS = 3
TOTAL_TIMEOUT_S = 20.0
MAX_BODY_BYTES = 10 * 1024 * 1024
POLL_INTERVAL_S = 300.0


class IcsFetchError(Exception):
    """kind: not_https, too_large, timeout, http_status or network; the message is only the kind."""

    def __init__(self, kind: str) -> None:
        super().__init__(kind)
        self.kind = kind


def ics_supported() -> bool:
    return sys.platform == "win32"


def is_valid_url(value: object) -> bool:
    """A string of at most 2000 characters that is an ``https`` URL with a host."""
    try:
        parts = urlsplit(value) if isinstance(value, str) and len(value) <= 2000 else None
        return parts is not None and parts.scheme == "https" and bool(parts.hostname)
    except ValueError:
        return False


async def _fetch(url: str, session: aiohttp.ClientSession) -> str:
    for _ in range(MAX_REDIRECTS + 1):
        if not is_valid_url(url):
            raise IcsFetchError("not_https")
        async with session.get(url, allow_redirects=False) as response:
            if response.status in (301, 302, 303, 307, 308):
                url = urljoin(str(response.url), response.headers.get("Location") or "")
                continue
            if response.status != 200:
                raise IcsFetchError("http_status")
            body = bytearray()
            async for chunk in response.content.iter_chunked(65536):
                body += chunk
                if len(body) > MAX_BODY_BYTES:
                    raise IcsFetchError("too_large")
            return body.decode("utf-8", errors="replace")
    raise IcsFetchError("http_status")


async def fetch_ics(url: str, *, session: aiohttp.ClientSession | None = None) -> str:
    try:
        async with asyncio.timeout(TOTAL_TIMEOUT_S):
            if session is not None:
                return await _fetch(url, session)
            async with aiohttp.ClientSession() as own:
                return await _fetch(url, own)
    except IcsFetchError:
        raise
    except TimeoutError:
        raise IcsFetchError("timeout") from None
    except (aiohttp.ClientError, ValueError, OSError):
        raise IcsFetchError("network") from None


_handler: Callable[[str, str], None] | None = None
_task: asyncio.Task | None = None


def register_handler(handler: Callable[[str, str], None] | None) -> None:
    global _handler
    _handler = handler


def current_link() -> str:
    # The link as the loop sees it, read at every call and never cached: the switch and the link can change.
    if not ics_supported() or not calendar_context_enabled():
        return ""
    return (os.environ.get(ENV_KEY) or "").strip()


async def run_loop(*, interval_s: float = POLL_INTERVAL_S, fetch=fetch_ics) -> None:
    while _handler is not None:
        if url := current_link():
            try:
                text = await fetch(url)
                if (handler := _handler) is not None and current_link() == url:  # switch or link may have changed
                    await asyncio.to_thread(handler, text, url)  # a 10 MB calendar must not block the event loop
            except Exception as exc:  # vnx-silent-except: the loop never crashes the server; the kind only is logged
                logger.warning("Calendar link fetch failed: %s", getattr(exc, "kind", "network"))
        await asyncio.sleep(interval_s)


def start_loop() -> None:
    global _task
    if _handler is not None and (_task is None or _task.done()):
        _task = asyncio.create_task(run_loop())


async def stop_loop() -> None:
    global _task
    task, _task = _task, None
    if task is not None:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
