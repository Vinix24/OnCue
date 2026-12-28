"""Settings are ONCUE_<X>; the pre-rebrand SALES_COPILOT_<X> still works for one release."""

from __future__ import annotations

import logging
import os

import pytest

from oncue.core import env_names
from oncue.wizard import front_door


def test_old_setting_name_still_works_and_logs_once(monkeypatch, caplog):
    monkeypatch.setattr(env_names, "_warned", set())
    monkeypatch.delenv("ONCUE_LICENSE_CHECK_URL", raising=False)
    monkeypatch.setenv("SALES_COPILOT_LICENSE_CHECK_URL", "https://old.example")
    with caplog.at_level(logging.WARNING):
        assert env_names.env_name("ONCUE_LICENSE_CHECK_URL") == "SALES_COPILOT_LICENSE_CHECK_URL"
        env_names.env_name("ONCUE_LICENSE_CHECK_URL")
    assert caplog.text.count("SALES_COPILOT_LICENSE_CHECK_URL is deprecated") == 1
    monkeypatch.setenv("ONCUE_LICENSE_CHECK_URL", "https://new.example")
    assert env_names.env_name("ONCUE_LICENSE_CHECK_URL") == "ONCUE_LICENSE_CHECK_URL"


def test_old_name_in_the_env_file_still_counts(monkeypatch):
    monkeypatch.setattr(env_names, "_warned", set())
    values = {"SALES_COPILOT_LICENSE": "SCP-key-1234"}
    monkeypatch.setattr(front_door, "read_env_value", values.get)
    assert front_door.license_present()


def test_an_empty_new_name_does_not_hide_a_filled_old_one():
    values = {"ONCUE_LICENSE": "", "SALES_COPILOT_LICENSE": "SCP-key-1234"}
    assert env_names.env_name("ONCUE_LICENSE", values.get) == "SALES_COPILOT_LICENSE"


@pytest.fixture(scope="module")
def exported():
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("ONCUE_LICENSE", "SCP-exported")
        yield


def test_conftest_strips_exported_oncue_settings(exported):
    assert "ONCUE_LICENSE" not in os.environ
