"""Calendar context holder, rule, switch and routes (phase 1)."""

from __future__ import annotations

import json
import logging
import os
from datetime import UTC, datetime, timedelta

import pytest
from fastapi import Request
from fastapi.testclient import TestClient

from oncue.core import calendar_context as cc
from tests import one_server
from tests.one_server import BASE, EVIL_ORIGIN, GOOD_ORIGIN

rs = one_server.rs

NOW = datetime(2030, 1, 7, 14, 0, tzinfo=UTC)
SECRET = "Secret board meeting"


def item(minutes: int = 0, service: str = "zoom.us", title: str = "Intro call") -> cc.CalendarItem:
    start = NOW + timedelta(minutes=minutes)
    return cc.CalendarItem(title, start, start + timedelta(minutes=30), service)


def raw(**over) -> dict:
    return {"title": SECRET, "start": NOW.isoformat(), "end": NOW.isoformat(), "service": "zoom.us", **over}


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    monkeypatch.setenv("CALENDAR_CONTEXT_ENABLED", "true")
    monkeypatch.setattr(cc, "_held", {})


def test_pick_rule() -> None:
    for minutes in (5, -10):
        assert cc.pick_call_item([item(minutes)], NOW) == item(minutes)
    for items in ([item(11)], [item(-11)], [item(0, "example.com")], []):
        assert cc.pick_call_item(items, NOW) is None
    assert cc.pick_call_item([item(8, title="far"), item(-2, title="near")], NOW).title == "near"


def test_current_off_is_none_and_clears() -> None:
    cc.set_items("shell", [item()], now=NOW)
    assert cc.current(NOW, enabled=lambda: True) == item()
    assert cc.current(NOW, enabled=lambda: False) is None
    assert cc.current(NOW, enabled=lambda: True) is None  # off cleared the holder


@pytest.mark.parametrize(
    ("source", "age", "counts"), [("shell", 120, True), ("shell", 121, False), ("ics", 130, True), ("ics", 601, False)]
)
def test_expiry_per_source(source, age, counts) -> None:
    cc.set_items(source, [item()], now=NOW - timedelta(seconds=age))
    assert (cc.current(NOW, enabled=lambda: True) is not None) is counts


@pytest.fixture
def client(rs, tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text("", encoding="utf-8")
    monkeypatch.setattr("oncue.core.env_writer._default_env_path", lambda: env)
    monkeypatch.setattr(os, "environ", os.environ.copy())
    monkeypatch.setenv("CALENDAR_CONTEXT_ENABLED", "true")
    with TestClient(rs.app, base_url=BASE, client=("127.0.0.1", 50000)) as c:
        yield c


def post(client, body, headers=GOOD_ORIGIN):
    return client.post("/api/context/calendar", json=body, headers=headers)


def test_get_gives_only_enabled(client, monkeypatch) -> None:
    url = "/api/context/calendar"
    assert client.get(url, headers=GOOD_ORIGIN).json() == {"enabled": True}
    for value in ("false", "maybe"):  # a broken value stays off
        monkeypatch.setenv("CALENDAR_CONTEXT_ENABLED", value)
        assert client.get(url, headers=GOOD_ORIGIN).json() == {"enabled": False}
    assert post(client, shell(), EVIL_ORIGIN).status_code == 403  # non-local is refused
    with TestClient(client.app, base_url=BASE, client=("203.0.113.5", 50000)) as remote:
        assert remote.get(url).status_code == 403


def test_post_replaces_shell_list_with_server_clock(client, monkeypatch, caplog) -> None:
    caplog.set_level(logging.INFO)
    assert post(client, shell(raw())).status_code == 200
    assert SECRET not in caplog.text and "1 item" in caplog.text  # counts only, never a title
    stamped, held = cc._held["shell"]
    assert abs(stamped - datetime.now(UTC)) < timedelta(seconds=5) and len(held) == 1
    monkeypatch.setenv("CALENDAR_CONTEXT_ENABLED", "false")  # off: 409, nothing changes
    assert post(client, shell()).status_code == 409 and cc._held["shell"] == (stamped, held)


def shell(*items):
    return {"source": "shell", "items": list(items)}


@pytest.mark.parametrize(
    "body",
    [
        b"{nope",
        [],
        {"source": "ics", "items": []},
        {"source": "shell", "items": "no"},
        shell(*[raw()] * 51),
        shell(raw(title="x" * 301)),
        shell(raw(start="2030-01-07T14:00:00")),
        shell(raw(notes="n")),
        {**shell(raw()), "extra": 1},
    ],
)
def test_malformed_body_is_400_and_changes_nothing(client, body) -> None:
    cc.set_items("shell", [item()], now=NOW)
    response = client.post(
        "/api/context/calendar", content=body if isinstance(body, bytes) else json.dumps(body), headers=GOOD_ORIGIN
    )
    assert response.status_code == 400
    assert cc._held["shell"] == (NOW, [item()])


def test_settings_toggle_off_clears_holder(client, monkeypatch) -> None:
    monkeypatch.setattr("oncue.notetaker.settings_api.list_audio_devices", lambda: [])
    cc.set_items("shell", [item()], now=NOW)
    url = "/api/settings/recording"
    assert client.post(url, json={"calendar_context": False}, headers=GOOD_ORIGIN).status_code == 200
    assert cc._held == {}


def test_switch_off_before_store_stores_nothing_and_post_is_409(client, monkeypatch) -> None:
    assert cc.set_items("shell", [item()], now=NOW, enabled=lambda: False) is False and cc._held == {}

    async def json_then_off(self):  # the user turns the switch off while the body is read
        monkeypatch.setenv("CALENDAR_CONTEXT_ENABLED", "false")
        cc.clear()
        return shell(raw())

    monkeypatch.setattr(Request, "json", json_then_off)
    assert post(client, shell(raw())).status_code == 409 and cc._held == {}
