"""The ICS link setting: the Recording tab route stores it in .env and never returns or echoes it."""

# ruff: noqa: F811  (the rs fixture comes from tests.one_server, used as an argument)
from __future__ import annotations

import os
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from oncue.core import calendar_context as cc
from oncue.core import calendar_ics_fetch as cf
from oncue.notetaker import settings_api
from tests.one_server import BASE, GOOD_ORIGIN, rs  # noqa: F401

SECRET = "https://calendar.example.test/private/tok3n-xyz.ics?key=s3cret"
HOST = "calendar.example.test"


@pytest.fixture
def client(rs, tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text("OTHER=keep\n", encoding="utf-8")
    monkeypatch.setattr("oncue.core.env_writer._default_env_path", lambda: env)
    monkeypatch.setattr(settings_api, "list_audio_devices", lambda: [])
    monkeypatch.setattr(os, "environ", os.environ.copy())
    monkeypatch.delenv(cf.ENV_KEY, raising=False)
    with TestClient(rs.app, base_url=BASE, client=("127.0.0.1", 50000)) as c:
        c.env_file = env
        c.save = lambda value: c.post("/api/settings/recording", json={"calendar_ics_url": value}, headers=GOOD_ORIGIN)
        c.read = lambda: c.get("/api/settings/recording", headers=GOOD_ORIGIN)
        yield c


def test_route_is_refused_where_unsupported(client, monkeypatch):
    monkeypatch.setattr(cf, "ics_supported", lambda: False)
    assert client.save(SECRET).status_code == 400 and client.read().json()["calendar_ics"]["supported"] is False
    assert "tok3n" not in client.env_file.read_text(encoding="utf-8")


def test_route_stores_reports_present_and_removes(client, monkeypatch):
    monkeypatch.setattr(cf, "ics_supported", lambda: True)
    assert client.save(SECRET).json() == {"ok": True}
    got = client.read()
    assert got.json()["calendar_ics"] == {"supported": True, "present": True}
    assert "tok3n" not in got.text and HOST not in got.text
    assert "tok3n-xyz" in client.env_file.read_text(encoding="utf-8")
    assert client.save("").json() == {"ok": True}
    assert client.read().json()["calendar_ics"]["present"] is False


@pytest.mark.parametrize(
    "value",
    [
        "http://x.example.test/a",
        "x.example.test",
        "https:///x",
        f"https://{HOST}/" + "a" * 2000,
        12,
        None,
        True,
        [SECRET],
    ],
)
def test_route_refuses_bad_values_without_echo(client, monkeypatch, value):
    monkeypatch.setattr(cf, "ics_supported", lambda: True)
    r = client.save(value)
    assert r.status_code == 400 and "example" not in r.text and "aaaa" not in r.text
    assert client.read().json()["calendar_ics"]["present"] is False


def test_removing_or_replacing_the_link_drops_the_held_ics_list(client, monkeypatch):
    monkeypatch.setattr(cf, "ics_supported", lambda: True)
    monkeypatch.setattr(cc, "_held", {})
    monkeypatch.setenv("CALENDAR_CONTEXT_ENABLED", "true")
    now = datetime.now(UTC)
    for body in ({"calendar_ics_url": ""}, {"calendar_ics_url": "https://calendar.example.test/new.ics"}):
        cc.set_items("ics", [cc.CalendarItem("old", now, now, "zoom.us")])
        cc.set_items("shell", [cc.CalendarItem("keep", now, now, "zoom.us")])
        assert client.post("/api/settings/recording", json=body, headers=GOOD_ORIGIN).status_code == 200
        assert set(cc._held) == {"shell"}
    cc.set_items("ics", [cc.CalendarItem("old", now, now, "zoom.us")])
    assert (
        client.post("/api/settings/recording", json={"calendar_ics_url": "http://bad"}, headers=GOOD_ORIGIN).status_code
        == 400
    )
    assert "ics" in cc._held  # a refused save changes nothing
