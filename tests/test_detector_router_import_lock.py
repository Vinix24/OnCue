"""Encoders built at the same time do the first ``transformers`` import one thread at a time."""

from __future__ import annotations

import sys
import threading
import time
from types import ModuleType

import pytest

from oncue.modules.detector import router


def test_only_one_thread_at_a_time_does_the_first_transformers_import(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = ModuleType("transformers")
    guard, start = threading.Lock(), threading.Barrier(3)
    inside, most, failures = 0, 0, []

    def lazy_attribute(name: str) -> object:
        nonlocal inside, most
        if name.startswith("__"):
            raise AttributeError(name)
        with guard:
            inside += 1
            most = max(most, inside)
        time.sleep(0.05)
        with guard:
            inside -= 1
        setattr(fake, name, object())  # loaded once, like the real lazy module
        return getattr(fake, name)

    def encoder(**_kwargs: object) -> None:
        from transformers import AutoModel, AutoTokenizer  # noqa: F401  # as HuggingFaceEncoder does

    def build() -> None:
        start.wait(timeout=5)
        try:
            router.build_encoder("some/model")
        except Exception as exc:
            failures.append(exc)

    fake.__getattr__ = lazy_attribute
    monkeypatch.setitem(sys.modules, "transformers", fake)
    monkeypatch.setattr(router, "HuggingFaceEncoder", encoder)
    monkeypatch.setattr(router, "embedding_model_cached", lambda _model: True)
    threads = [threading.Thread(target=build) for _ in range(3)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)

    assert failures == []
    assert most == 1
