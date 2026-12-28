"""Offline-first revocation cache: TTL, phone-home, offline grace, enum status."""

from __future__ import annotations

import json
import logging
import urllib.error
from pathlib import Path
from unittest import mock

import pytest

from oncue import __version__
from oncue.auth import revocation_cache
from oncue.auth.revocation_cache import RevocationStatus

_WORKER_URL = "https://license-worker.vincentvandeth.workers.dev"


def _response(body: bytes = b"") -> mock.MagicMock:
    response = mock.MagicMock()
    response.__enter__.return_value = response
    response.read.return_value = body
    return response


def _capture_base_urls(monkeypatch, tmp_path) -> list[str]:
    captured: list[str] = []

    def _capture(license_id: str, base_url: str) -> dict | None:
        captured.append(base_url)
        return {"revoked": False}

    monkeypatch.setattr(revocation_cache, "_CACHE_PATH", tmp_path / "rc.json")
    monkeypatch.setattr(revocation_cache, "_fetch_revocation", _capture)
    return captured


def test_empty_license_id_is_never_revoked() -> None:
    assert revocation_cache.check_revoked("") is RevocationStatus.ENTITLED


def test_fresh_cache_used_without_phoning_home(monkeypatch, tmp_path) -> None:
    cache = tmp_path / "rc.json"
    monkeypatch.setattr(revocation_cache, "_CACHE_PATH", cache)
    monkeypatch.setattr(revocation_cache, "_now", lambda: 1000.0)
    cache.write_text(json.dumps({"abc": {"revoked": True, "expires_at": 0, "checked_at": 1000.0}}))

    def _boom(license_id: str, base_url: str) -> dict | None:
        raise AssertionError("must not phone home while cache is fresh")

    monkeypatch.setattr(revocation_cache, "_fetch_revocation", _boom)
    assert revocation_cache.check_revoked("abc") is RevocationStatus.REVOKED


def test_stale_cache_triggers_phone_home(monkeypatch, tmp_path) -> None:
    cache = tmp_path / "rc.json"
    monkeypatch.setattr(revocation_cache, "_CACHE_PATH", cache)
    monkeypatch.setattr(revocation_cache, "_now", lambda: 10_000_000.0)
    cache.write_text(json.dumps({"abc": {"revoked": False, "expires_at": 0, "checked_at": 0.0}}))
    monkeypatch.setattr(revocation_cache, "_fetch_revocation", lambda lid, url: {"revoked": True})
    assert revocation_cache.check_revoked("abc") is RevocationStatus.REVOKED


def test_offline_falls_back_to_prior_cache(monkeypatch, tmp_path) -> None:
    cache = tmp_path / "rc.json"
    monkeypatch.setattr(revocation_cache, "_CACHE_PATH", cache)
    monkeypatch.setattr(revocation_cache, "_now", lambda: 10_000_000.0)
    cache.write_text(json.dumps({"abc": {"revoked": True, "expires_at": 0, "checked_at": 0.0}}))
    monkeypatch.setattr(revocation_cache, "_fetch_revocation", lambda lid, url: None)
    assert revocation_cache.check_revoked("abc") is RevocationStatus.REVOKED


def test_offline_without_cache_fails_open_for_free(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(revocation_cache, "_CACHE_PATH", tmp_path / "rc.json")
    monkeypatch.setattr(revocation_cache, "_fetch_revocation", lambda lid, url: None)
    assert revocation_cache.check_revoked("unknown-id", tier="free") is RevocationStatus.ENTITLED


def test_offline_without_cache_fails_closed_for_pro_inside_grace(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(revocation_cache, "_CACHE_PATH", tmp_path / "rc.json")
    monkeypatch.setattr(revocation_cache, "_fetch_revocation", lambda lid, url: None)
    monkeypatch.setattr(revocation_cache, "_now", lambda: 1000.0)
    monkeypatch.setenv("SCP_REVOCATION_GRACE_S", "3600")
    assert revocation_cache.check_revoked("unknown-id", tier="pro") is RevocationStatus.UNAVAILABLE


def test_offline_without_cache_fails_closed_for_pro_after_grace(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(revocation_cache, "_CACHE_PATH", tmp_path / "rc.json")
    monkeypatch.setattr(revocation_cache, "_fetch_revocation", lambda lid, url: None)
    monkeypatch.setattr(revocation_cache, "_now", lambda: 100_000.0)
    monkeypatch.setenv("SCP_REVOCATION_GRACE_S", "60")
    # Seed a last_success_at far enough in the past to exceed the grace window.
    cache = tmp_path / "rc.json"
    cache.write_text(json.dumps({"_meta": {"last_success_at": 99_000.0}}))
    assert revocation_cache.check_revoked("unknown-id", tier="pro") is RevocationStatus.REVOKED


def test_successful_fetch_resets_last_success_at(monkeypatch, tmp_path) -> None:
    cache = tmp_path / "rc.json"
    monkeypatch.setattr(revocation_cache, "_CACHE_PATH", cache)
    monkeypatch.setattr(revocation_cache, "_now", lambda: 1000.0)
    monkeypatch.setattr(
        revocation_cache,
        "_fetch_revocation",
        lambda lid, url: {"revoked": False},
    )
    revocation_cache.check_revoked("abc", tier="pro")
    data = json.loads(cache.read_text(encoding="utf-8"))
    assert data["_meta"]["last_success_at"] == 1000.0


def test_stale_revoked_false_cache_exceeding_grace_is_unavailable_for_pro(monkeypatch, tmp_path) -> None:
    """A stale 'revoked=false' must not entitle Pro once the grace window closes."""
    cache = tmp_path / "rc.json"
    monkeypatch.setattr(revocation_cache, "_CACHE_PATH", cache)
    monkeypatch.setattr(revocation_cache, "_now", lambda: 10_000_000.0)
    monkeypatch.setenv("SCP_REVOCATION_GRACE_S", "60")
    cache.write_text(
        json.dumps(
            {
                "abc": {"revoked": False, "expires_at": 0, "checked_at": 0.0},
                "_meta": {"last_success_at": 9_999_000.0},
            }
        )
    )
    monkeypatch.setattr(revocation_cache, "_fetch_revocation", lambda lid, url: None)
    assert revocation_cache.check_revoked("abc", tier="pro") is RevocationStatus.UNAVAILABLE


def test_release_build_phones_the_live_license_worker(monkeypatch, tmp_path) -> None:
    """The embedded release default is the deployed Cloudflare Worker."""
    captured = _capture_base_urls(monkeypatch, tmp_path)
    monkeypatch.setattr(revocation_cache, "_is_dev_build", lambda: False)
    monkeypatch.delenv("ONCUE_LICENSE_CHECK_URL", raising=False)

    revocation_cache.check_revoked("release-id", tier="pro")

    assert captured == [_WORKER_URL]
    assert revocation_cache._DEFAULT_URL == _WORKER_URL


@pytest.mark.parametrize("url_env", ["ONCUE_LICENSE_CHECK_URL", "SALES_COPILOT_LICENSE_CHECK_URL"])
def test_release_build_ignores_url_override(monkeypatch, tmp_path, url_env) -> None:
    """Release builds must not let the check URL setting (new or old name) redirect the check."""
    captured = _capture_base_urls(monkeypatch, tmp_path)
    monkeypatch.setattr(revocation_cache, "_is_dev_build", lambda: False)
    monkeypatch.setenv(url_env, "https://override.invalid")

    revocation_cache.check_revoked("release-id", tier="pro")

    assert captured == [_WORKER_URL]


@pytest.mark.parametrize("url_env", ["ONCUE_LICENSE_CHECK_URL", "SALES_COPILOT_LICENSE_CHECK_URL"])
def test_dev_build_honours_url_override(monkeypatch, tmp_path, url_env) -> None:
    """The check URL setting (new or old name) is honored only when _dev_keys is present."""
    captured = _capture_base_urls(monkeypatch, tmp_path)
    monkeypatch.setattr(revocation_cache, "_is_dev_build", lambda: True)
    monkeypatch.setenv(url_env, "https://override.invalid")

    revocation_cache.check_revoked("dev-id", tier="pro")

    assert captured == ["https://override.invalid"]


def test_revocation_request_sends_oncue_user_agent(monkeypatch) -> None:
    """Cloudflare rejects ``Python-urllib/x.y``; the request must identify as OnCue."""
    captured: list = []

    def _fake_urlopen(request, timeout):  # noqa: ANN001, ARG001
        captured.append(request)
        return _response(b'{"revoked": false, "expires_at": 0}')

    monkeypatch.setattr(revocation_cache.urllib.request, "urlopen", _fake_urlopen)

    assert revocation_cache._fetch_revocation("abc", _WORKER_URL) == {"revoked": False, "expires_at": 0}

    headers = {key.lower(): value for key, value in captured[0].headers.items()}
    assert headers["user-agent"] == f"OnCue/{__version__}"
    assert not headers["user-agent"].lower().startswith("python-urllib")
    assert headers["content-type"] == "application/json"


def test_forbidden_revocation_check_is_unavailable_with_one_warning(monkeypatch, tmp_path, caplog) -> None:
    """A blocked (403) check is a failed check, never a revocation -- and it is logged once."""
    monkeypatch.setattr(revocation_cache, "_CACHE_PATH", tmp_path / "rc.json")
    monkeypatch.setattr(revocation_cache, "_now", lambda: 1000.0)

    def _forbidden(request, timeout):  # noqa: ANN001, ARG001
        raise urllib.error.HTTPError(request.full_url, 403, "Forbidden", {}, None)

    monkeypatch.setattr(revocation_cache.urllib.request, "urlopen", _forbidden)

    with caplog.at_level(logging.WARNING, logger="oncue.auth.revocation_cache"):
        status = revocation_cache.check_revoked("blocked-id", tier="pro")

    assert status is RevocationStatus.UNAVAILABLE
    warnings = [record for record in caplog.records if record.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "403" in warnings[0].getMessage()


def test_no_parked_domain_reference_under_src_or_config() -> None:
    """The parked salescopilot.app domain must never come back into shipped code."""
    root = Path(__file__).resolve().parents[2]
    offenders: list[str] = []
    for folder in ("src", "config"):
        base = root / folder
        assert base.is_dir(), f"expected {base} to exist"
        for path in sorted(base.rglob("*")):
            if not path.is_file():
                continue
            try:
                text = path.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue
            if "salescopilot.app" in text:
                offenders.append(str(path.relative_to(root)))
    assert offenders == []


def _pre_rename_install(monkeypatch, tmp_path) -> tuple[Path, Path]:
    """An offline install that has only the cache file from before the rename."""
    old = tmp_path / ".sales_copilot" / "revocation_cache.json"
    new = tmp_path / ".oncue" / "revocation_cache.json"
    old.parent.mkdir()
    old.write_text(
        json.dumps(
            {
                "revoked-id": {"revoked": True, "expires_at": 0, "checked_at": 0.0},
                "_meta": {"last_success_at": 0.0, revocation_cache._DEGRADED_META_KEY: ["degraded-id"]},
            }
        )
    )
    monkeypatch.setattr(revocation_cache, "_LEGACY_CACHE_PATH", old)
    monkeypatch.setattr(revocation_cache, "_CACHE_PATH", new)
    monkeypatch.setattr(revocation_cache, "_now", lambda: 10_000_000.0)
    monkeypatch.setattr(revocation_cache, "_fetch_revocation", lambda lid, url: None)
    return old, new


def test_pre_rename_cache_is_honoured_while_new_cache_is_absent(monkeypatch, tmp_path) -> None:
    _pre_rename_install(monkeypatch, tmp_path)
    assert revocation_cache.is_degraded("degraded-id")
    assert revocation_cache.check_revoked("revoked-id") is RevocationStatus.REVOKED
    # The old last_success_at still counts, so an outage does not open a fresh grace window.
    assert revocation_cache.check_revoked("unknown-id", tier="pro") is RevocationStatus.REVOKED


def test_pre_rename_cache_is_ignored_once_new_cache_exists(monkeypatch, tmp_path) -> None:
    _, new = _pre_rename_install(monkeypatch, tmp_path)
    assert revocation_cache.is_degraded("degraded-id")  # the old file counts until the new one exists
    new.parent.mkdir()
    new.write_text("{}")
    assert not revocation_cache.is_degraded("degraded-id")
    assert revocation_cache.check_revoked("revoked-id") is RevocationStatus.ENTITLED


def test_write_goes_to_new_cache_and_leaves_pre_rename_cache_unchanged(monkeypatch, tmp_path) -> None:
    old, new = _pre_rename_install(monkeypatch, tmp_path)
    before = old.read_bytes()
    revocation_cache.mark_degraded("second-id")
    written = json.loads(new.read_text())
    assert written["_meta"][revocation_cache._DEGRADED_META_KEY] == ["degraded-id", "second-id"]
    assert written["_meta"]["last_success_at"] == 0.0
    assert written["revoked-id"]["revoked"] is True
    assert old.read_bytes() == before
