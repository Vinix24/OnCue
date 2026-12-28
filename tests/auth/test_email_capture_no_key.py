"""The email capture records leads but never mints or returns a license key."""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path

import pytest

from oncue.auth import email_capture, startup_check
from oncue.auth.email_capture import LeadRequest, capture_lead
from oncue.auth.feature_policy import FeaturePolicy
from oncue.auth.license_format import FREE_FEATURES, PRO_UPGRADE_URL
from oncue.auth.startup_check import check_license_at_startup
from oncue.core import i18n

_REPO = Path(__file__).resolve().parents[2]
_KEYS = ("lead_ok", "lead_exists", "grace_active", "grace_expired", "key_invalid", "key_expired", "key_revoked")


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LANGUAGE", "en")
    monkeypatch.setenv("ONCUE_LICENSE", "")


@pytest.fixture()
def leads(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / ".vnx-data" / "leads.ndjson"
    monkeypatch.setattr(email_capture, "LEADS_FILE", path)
    return path


@pytest.mark.asyncio
async def test_capture_lead_records_lead_without_key_or_secret(leads: Path) -> None:
    resp = await capture_lead(LeadRequest(email="Lead@Test.com", source="dashboard"))
    assert resp.status == "ok"
    assert "license_key" not in resp.model_dump()
    assert PRO_UPGRADE_URL in resp.message
    record = json.loads(leads.read_text(encoding="utf-8").strip())
    assert record["email"] == "lead@test.com"
    assert not {"license_key", "issued_at", "expires_at"} & record.keys()
    assert leads.stat().st_mode & 0o777 == 0o600


@pytest.mark.asyncio
async def test_capture_lead_existing_email_returns_exists(leads: Path) -> None:
    req = LeadRequest(email="dupe@test.com")
    await capture_lead(req)
    again = await capture_lead(req)
    assert again.status == "exists"
    assert "license_key" not in again.model_dump()
    assert len(leads.read_text().splitlines()) == 1


@pytest.mark.parametrize("age_days", [0, 30])
def test_grace_messages_do_not_promise_a_free_key(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, age_days: int
) -> None:
    marker = tmp_path / "marker"
    marker.touch()
    old = time.time() - age_days * 86400
    os.utime(marker, (old, old))
    monkeypatch.setattr(startup_check, "_GRACE_MARKER", marker)
    message = check_license_at_startup()[1].lower()
    assert PRO_UPGRADE_URL in message
    assert "request a free" not in message


def test_license_capture_texts_exist_in_both_languages() -> None:
    for lang in ("en", "nl"):
        for key in _KEYS:
            text = i18n.t(f"license_capture.{key}", lang=lang, url="U", days=3, date="D")
            assert text != f"license_capture.{key}"
            assert "U" in text


def test_free_tier_asks_for_no_key() -> None:
    policy = FeaturePolicy()
    assert FREE_FEATURES
    assert all(policy.allows(feature) for feature in FREE_FEATURES)


def test_python_and_dashboard_upgrade_url_agree() -> None:
    """The Python mirror and the dashboard constant are the one live Pro page."""
    expected = "https://oncueassistant.com"
    assert PRO_UPGRADE_URL == expected
    js = (_REPO / "dashboard/js/constants.js").read_text(encoding="utf-8")
    match = re.search(r'PRO_UPGRADE_URL\s*=\s*"([^"]+)"', js)
    assert match is not None
    assert match.group(1) == expected
