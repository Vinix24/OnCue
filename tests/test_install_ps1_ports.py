"""The Windows installer's final message and .env.example point at the one server on 8760."""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INSTALL = (ROOT / "scripts" / "install.ps1").read_text(encoding="utf-8")


def test_final_message_points_at_the_one_server() -> None:
    assert "http://localhost:8760/ " in INSTALL
    assert "http://localhost:8760/record" in INSTALL
    assert "8780" not in INSTALL


def test_dashboard_is_named_only_for_the_full_profile() -> None:
    line = next(i for i, text in enumerate(INSTALL.splitlines()) if "localhost:8760/dashboard" in text)
    guard = INSTALL.splitlines()[line - 1]
    assert "InstallProfile -eq 'full'" in guard
    assert INSTALL.count("localhost:8760/dashboard") == 1


def test_no_switch_off_block_for_the_notetaker_profile() -> None:
    assert "switch OFF" not in INSTALL
    assert "AI detectie" not in INSTALL
    assert "InstallProfile -eq 'notetaker'" not in INSTALL.split("OnCue is installed")[1]


def test_no_recorder_port_in_installer_or_env_example() -> None:
    assert "RECORDER_PORT" not in INSTALL
    assert "RECORDER_PORT" not in (ROOT / ".env.example").read_text(encoding="utf-8")
