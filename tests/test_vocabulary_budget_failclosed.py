"""The vocabulary budget check never stops startup, whatever the tokenizer does."""

from __future__ import annotations

import importlib.util
import json
import logging
import os
import subprocess
import sys
import types
from pathlib import Path
from typing import Any

import pytest

from oncue.modules.transcriber import vocabulary
from oncue.modules.transcriber.vocabulary import (
    TokenizerUnavailableError,
    VocabularyConfig,
    check_budget,
    warn_if_over_budget,
)

CONFIG = VocabularyConfig(enabled=True, language="nl", description="", prompt_prefix="Termen", terms=("a", "b"))
ROOT = Path(__file__).resolve().parents[1]


def _fake_tokenizer(monkeypatch: pytest.MonkeyPatch, loader: Any) -> None:
    """Replace the one loader seam: no mlx_whisper import happens in these tests."""
    module = types.SimpleNamespace(get_encoding=loader)
    monkeypatch.setattr(vocabulary, "_load_tokenizer_module", lambda: module)
    vocabulary._logged.clear()


@pytest.mark.parametrize("error", [FileNotFoundError("multilingual.tiktoken"), RuntimeError("broken")])
def test_loader_failure_does_not_raise_and_logs_info(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, error: Exception
) -> None:
    def loader(_name: str) -> Any:
        raise error

    _fake_tokenizer(monkeypatch, loader)
    with caplog.at_level(logging.INFO):
        assert warn_if_over_budget(CONFIG, "x.yaml") is None
    assert [r.levelno for r in caplog.records] == [logging.INFO]
    with pytest.raises(TokenizerUnavailableError):
        check_budget(CONFIG)


def test_count_failure_stays_visible_and_does_not_raise(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    class Broken:
        def encode(self, _text: str) -> list[int]:
            raise ValueError("bad")

    _fake_tokenizer(monkeypatch, lambda _name: Broken())
    with caplog.at_level(logging.INFO):
        assert warn_if_over_budget(CONFIG) is None
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]
    with pytest.raises(TokenizerUnavailableError):
        check_budget(CONFIG)


def test_missing_tokenizer_package_logs_info_only(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def missing() -> Any:
        raise ImportError("mlx_whisper is not installed")

    monkeypatch.setattr(vocabulary, "_load_tokenizer_module", missing)
    vocabulary._logged.clear()
    with caplog.at_level(logging.INFO):
        assert warn_if_over_budget(CONFIG) is None
    assert [r.levelno for r in caplog.records] == [logging.INFO]
    with pytest.raises(TokenizerUnavailableError, match="not installed"):
        check_budget(CONFIG)


def test_tokenizer_loader_import_error_is_reported_as_not_installed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An ImportError from the loader keeps the user-facing "not installed" wording."""

    def missing() -> Any:
        raise ImportError("mlx_whisper is not installed")

    monkeypatch.setattr(vocabulary, "_load_tokenizer_module", missing)
    with pytest.raises(TokenizerUnavailableError, match="not installed"):
        vocabulary._encoding()


def test_tokenizer_loader_other_failure_is_reported_with_repr(monkeypatch: pytest.MonkeyPatch) -> None:
    """A corrupt tokenizer file must surface the exception repr, not "not installed"."""

    def broken() -> Any:
        raise FileNotFoundError("/nonexistent/tokenizer.py")

    monkeypatch.setattr(vocabulary, "_load_tokenizer_module", broken)
    with pytest.raises(TokenizerUnavailableError, match="FileNotFoundError"):
        vocabulary._encoding()


def test_budget_check_does_not_load_numba_or_mlx() -> None:
    """The shipped vocabulary check must not import the mlx_whisper package (numba, llvmlite, mlx.core).

    Under Hardened Runtime llvmlite's executable-memory mapping SIGKILLs the signed app, so
    ``check_budget`` loads only mlx_whisper/tokenizer.py by file path. A fresh subprocess proves
    the module set; the second import (normal package import) is only done after that check.
    """
    if importlib.util.find_spec("mlx_whisper") is None:
        pytest.skip("mlx-whisper is not installed, so the tokenizer cannot be counted")
    if importlib.util.find_spec("tiktoken") is None:
        pytest.skip("tiktoken is not installed, so the tokenizer cannot be counted")

    script = """
import json
import sys

from oncue.modules.transcriber import vocabulary

config = vocabulary.load_vocabulary_config("config/transcription_vocabulary.yaml")
report = vocabulary.check_budget(config)
loaded = [name for name in ("mlx_whisper", "numba", "llvmlite", "mlx.core") if name in sys.modules]

from mlx_whisper.tokenizer import get_encoding

expected = len(get_encoding("multilingual").encode(" " + config.initial_prompt))
print(json.dumps({"loaded": loaded, "tokens": report.tokens, "expected": expected}))
"""
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT / "src")
    proc = subprocess.run(
        [sys.executable, "-c", script],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    result = json.loads(proc.stdout.strip().splitlines()[-1])
    assert result["loaded"] == []
    assert result["tokens"] == result["expected"]
