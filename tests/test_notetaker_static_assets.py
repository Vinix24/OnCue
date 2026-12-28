"""Every local script and stylesheet the notetaker pages load is served by the notetaker app."""

# ruff: noqa: F811  (the rs fixture comes from tests.one_server, used as an argument)
from __future__ import annotations

import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from tests.one_server import BASE, GOOD_ORIGIN, rs  # noqa: F401

DASHBOARD = Path(__file__).resolve().parent.parent / "dashboard"
PAGES = ("library.html", "recorder.html", "bar.html")
_ASSET_RE = re.compile(r'<(?:script\b[^>]*\bsrc|link\b[^>]*\bhref)="(/(?:js|css)/[^"?#]+)"')


def _assets() -> list[tuple[str, str]]:
    found = [(page, path) for page in PAGES for path in _ASSET_RE.findall((DASHBOARD / page).read_text("utf-8"))]
    assert found, "no local assets collected"
    return found


@pytest.mark.parametrize(("page", "path"), _assets())
def test_page_asset_is_served(rs, page: str, path: str) -> None:
    with TestClient(rs.app, base_url=BASE, client=("127.0.0.1", 50000)) as client:
        response = client.get(path, headers=GOOD_ORIGIN)
    assert response.status_code == 200, f"{page} loads {path}"
