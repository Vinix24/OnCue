"""Tests for the browser open of a manual ``python -m oncue`` start (open_front_door)."""

from __future__ import annotations

import pytest

from oncue import __main__ as main_mod


def test_opens_the_one_server_page_on_its_port(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ONCUE_NO_BROWSER", raising=False)
    opened: list[str] = []
    url = main_mod.open_front_door(8761, opener=opened.append, wait_ready=lambda _p: True)
    assert url == "http://127.0.0.1:8761/"
    assert opened == ["http://127.0.0.1:8761/"]


def test_no_browser_flag_skips_open(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ONCUE_NO_BROWSER", "1")
    opened: list[str] = []
    url = main_mod.open_front_door(8760, opener=opened.append, wait_ready=lambda _p: True)
    assert url is None
    assert opened == []


def test_skips_open_when_hub_never_ready(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ONCUE_NO_BROWSER", raising=False)
    opened: list[str] = []
    url = main_mod.open_front_door(8760, opener=opened.append, wait_ready=lambda _p: False)
    assert url is None
    assert opened == []
