"""The private ICS link: the setting, the fetch and the loop; the link never shows in output."""

# ruff: noqa: F811  (the rs fixture comes from tests.one_server, used as an argument)
from __future__ import annotations

import asyncio
import logging

import aiohttp
import pytest
from yarl import URL

from oncue.core import calendar_ics_fetch as cf

SECRET = "https://calendar.example.test/private/tok3n-xyz.ics?key=s3cret"
HOST = "calendar.example.test"
MOVED = (302, {"Location": "/b.ics"}, ())


class Session:
    """A stubbed transport: each item is (status, headers, chunks) or an exception to raise."""

    def __init__(self, *items):
        self.items, self.requested, self.read, self.url, self.content = list(items), [], 0, URL(SECRET), self

    def get(self, url, **kw):
        self.requested.append(url)
        if isinstance(item := self.items.pop(0), Exception):
            raise item
        self.status, self.headers, self.chunks = item
        return self

    async def iter_chunked(self, _n):
        for chunk in self.chunks:
            self.read += len(chunk)
            yield chunk

    async def __aenter__(self):
        await asyncio.sleep(1 if self.status == "slow" else 0)
        return self

    async def __aexit__(self, *a):
        return False


def refused(kind, *items, url=SECRET):
    session = Session(*items)
    with pytest.raises(cf.IcsFetchError, match=f"^{kind}$") as info:
        asyncio.run(cf.fetch_ics(url, session=session))
    assert HOST not in repr(info.value) and info.value.__cause__ is None
    return session


def test_scheme_redirects_and_decoding():
    assert refused("not_https", url=f"http://{HOST}/a.ics").requested == []
    assert len(refused("not_https", (302, {"Location": f"http://{HOST}/x"}, ())).requested) == 1
    assert len(refused("http_status", *[MOVED] * 4).requested) == 4
    session = Session(MOVED, (200, {}, (b"a\xffb",)))
    assert asyncio.run(cf.fetch_ics(SECRET, session=session)) == "a�b" and session.requested[1].endswith("/b.ics")


def test_cap_timeout_network_and_status(monkeypatch):
    assert refused("too_large", (200, {}, [b"x" * 4 * 1024 * 1024] * 10)).read <= 12 * 1024 * 1024
    monkeypatch.setattr(cf, "TOTAL_TIMEOUT_S", 0.05)
    refused("timeout", ("slow", {}, ()))
    refused("network", aiohttp.ClientConnectionError(SECRET))
    for code in (404, 500):
        refused("http_status", (code, {}, ()))


async def run_loop(fetch_fn):
    task = asyncio.create_task(cf.run_loop(interval_s=0, fetch=fetch_fn))
    await asyncio.sleep(0.1)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


@pytest.fixture
def loop_env(monkeypatch):
    state = {"on": True, "got": [], "urls": []}
    monkeypatch.setattr(cf, "ics_supported", lambda: True)
    monkeypatch.setattr(cf, "calendar_context_enabled", lambda: state["on"])
    monkeypatch.setenv(cf.ENV_KEY, SECRET)
    cf.register_handler(lambda text, url: state["got"].append(text))
    yield state
    cf.register_handler(None)


def test_failures_log_the_kind_only(loop_env, caplog):
    caplog.set_level(logging.DEBUG)
    kinds = ("not_https", "too_large", "timeout", "http_status", "network")
    calls = iter([*(cf.IcsFetchError(k) for k in kinds), RuntimeError(SECRET)])

    async def failing(url):
        raise next(calls)

    asyncio.run(run_loop(failing))
    assert all(f"failed: {kind}" in caplog.text for kind in kinds)
    assert not any(bit in caplog.text for bit in (HOST, "s3cret", "tok3n"))


def test_loop_needs_a_handler_and_rereads_the_link_each_round(loop_env, monkeypatch):
    async def fetch_fn(url):
        loop_env["urls"].append(url)
        monkeypatch.setenv(cf.ENV_KEY, SECRET + "2")
        return "text"

    cf.register_handler(None)
    asyncio.run(run_loop(fetch_fn))
    assert loop_env["urls"] == [] and cf._task is None
    cf.register_handler(lambda text, url: loop_env["got"].append(text))
    asyncio.run(run_loop(fetch_fn))
    assert loop_env["got"][0] == "text" and loop_env["urls"][:2] == [SECRET, SECRET + "2"]


def test_text_is_dropped_when_the_switch_or_link_goes_off_during_the_fetch(loop_env, monkeypatch):
    async def switch_off(url):
        loop_env["urls"].append(url)
        loop_env["on"] = False
        return "text"

    asyncio.run(run_loop(switch_off))
    assert loop_env["urls"] == [SECRET] and loop_env["got"] == []  # nor a second fetch
    loop_env["on"] = True

    async def link_removed(url):
        monkeypatch.setenv(cf.ENV_KEY, "")
        return "text"

    asyncio.run(run_loop(link_removed))
    assert loop_env["got"] == []


def test_text_is_dropped_when_the_link_is_replaced_during_the_fetch(loop_env, monkeypatch):
    async def replaced(url):
        loop_env["urls"].append(url)
        monkeypatch.setenv(cf.ENV_KEY, "https://calendar.example.test/other/feed.ics")
        return "text from the old link"

    async def one_round():
        task = asyncio.create_task(cf.run_loop(interval_s=3600, fetch=replaced))
        await asyncio.sleep(0.1)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    asyncio.run(one_round())
    assert loop_env["urls"] == [SECRET] and loop_env["got"] == []
