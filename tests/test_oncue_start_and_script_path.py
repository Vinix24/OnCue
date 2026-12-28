"""`oncue start` starts the server, and script tracking finds its file in the packaged app."""

from __future__ import annotations

import sys

import pytest

import oncue.__main__ as entry
from oncue.core import paths
from oncue.modules.coaching.script_tracker import load_script_points
from oncue.server import main as server_main


@pytest.fixture()
def no_app_setup(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(entry, "ensure_app_support_tree", lambda: None)
    monkeypatch.setattr(entry, "seed_app_support_defaults", lambda: None)


@pytest.mark.parametrize("rest", [[], ["--port", "8770"], ["--login"]])
def test_start_is_the_same_as_no_word(no_app_setup, monkeypatch, rest) -> None:
    calls: list[tuple] = []
    monkeypatch.setattr(server_main, "serve_or_report", lambda argv, **kw: calls.append((argv, kw)) or 0)
    for words in (rest, ["start", *rest]):
        monkeypatch.setattr(sys, "argv", ["oncue", *words])
        with pytest.raises(SystemExit):
            entry.main()
    assert calls[0] == calls[1]
    assert calls[1][0] == rest


@pytest.mark.parametrize("words", [["stop"], ["start", "start"]])
def test_an_unknown_word_is_refused(no_app_setup, monkeypatch, capsys, words) -> None:
    monkeypatch.setattr(sys, "argv", ["oncue", *words])
    with pytest.raises(SystemExit) as stopped:
        entry.main()
    assert stopped.value.code == 2
    assert f"unrecognized arguments: {words[-1]}" in capsys.readouterr().err


def test_the_default_script_loads_from_the_frozen_bundle(monkeypatch, tmp_path) -> None:
    script = tmp_path / "Contents" / "Resources" / "config" / "scripts" / "default.yaml"
    script.parent.mkdir(parents=True)
    script.write_text("script:\n  - id: bundled-point\n", encoding="utf-8")
    monkeypatch.setattr(paths, "is_frozen_app", lambda: True)
    monkeypatch.setattr(paths, "resolve_app_support", lambda: tmp_path / "support")
    monkeypatch.setattr(sys, "executable", str(tmp_path / "Contents" / "MacOS" / "python"))

    assert [p.id for p in load_script_points("config/scripts/default.yaml")] == ["bundled-point"]
