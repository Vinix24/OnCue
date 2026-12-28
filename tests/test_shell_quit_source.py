"""The shell may only call NSApp.terminate through the run loop hand-over.

Called from a main-queue block, the `.terminateLater` reply never runs and the app hangs on quit.
The bar delegate in main.swift has no `.terminateLater`, so it is not covered.
"""

from __future__ import annotations

from pathlib import Path

import pytest

SOURCES = Path(__file__).resolve().parents[1] / "native" / "oncue-bar" / "Sources" / "OnCueBar"
HANDOVER = "runFromMainRunLoop { NSApp.terminate(nil) }"


@pytest.mark.parametrize("name", ["QuitCoordinator.swift", "ShellAppDelegate.swift"])
def test_shell_terminates_only_from_the_run_loop(name: str) -> None:
    text = (SOURCES / name).read_text(encoding="utf-8")
    assert "NSApp.terminate(" not in text.replace(HANDOVER, "")


def test_the_helper_and_its_users_exist() -> None:
    coordinator = (SOURCES / "QuitCoordinator.swift").read_text(encoding="utf-8")
    delegate = (SOURCES / "ShellAppDelegate.swift").read_text(encoding="utf-8")
    assert HANDOVER in coordinator
    assert coordinator.count("requestTermination()") == 3  # definition and both quit paths
    assert "setEventHandler { requestTermination() }" in delegate


def test_the_shell_empties_only_the_page_cache_before_the_server_starts() -> None:
    delegate = (SOURCES / "ShellAppDelegate.swift").read_text(encoding="utf-8")
    launch = delegate.split("func applicationDidFinishLaunching", 1)[1].split("\n    }\n", 1)[0]
    clearing = launch.split("WKWebsiteDataStore.default().removeData(", 1)[1]
    types = clearing.split("ofTypes: [", 1)[1].split("]", 1)[0]
    assert types == "WKWebsiteDataTypeDiskCache, WKWebsiteDataTypeMemoryCache"
    assert launch.count("supervisor.start()") == 1
    assert clearing.split("{", 1)[1].strip() == "[weak self] in self?.supervisor.start() }"
