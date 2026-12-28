"""The AI service per recording (ADR-013, P2d1): the stored choice routes the work after the recording."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from oncue.core import ai_services as reg
from oncue.core import ai_services_sync as sync
from oncue.core import llm_routing
from oncue.core import recording_ai_choice as choice_mod
from oncue.core import recording_summaries as rs
from oncue.core.config import DetectorConfig
from oncue.core.llm_routing import RecordingServiceUnavailableError, resolve_llm
from oncue.core.privacy_gate import PrivacyGateError

LOOP, PUBLIC = "http://127.0.0.1:9/v1", "https://llm.example.com/v1"


class _Client:
    def __init__(self, calls: list[dict[str, Any]], route: Any) -> None:
        self._calls, self._route = calls, route

    def create(self, **kwargs: Any) -> Any:
        self._calls.append({"service": (self._route.service or {}).get("id"), "model": kwargs["model"]})
        model = kwargs["response_model"]
        return model(**{n: ("x" if f.annotation is str else ["x"]) for n, f in model.model_fields.items()})


@pytest.fixture
def calls(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """The client factory: records every call that reaches a client; no network."""
    (tmp_path / ".env").write_text("", encoding="utf-8")
    monkeypatch.setattr("oncue.core.env_writer._default_env_path", lambda: tmp_path / ".env")
    monkeypatch.setattr(reg, "_path", lambda: tmp_path / "ai_services.json")
    monkeypatch.setattr(llm_routing, "_register_cache", None)
    for name in ("LLM_PROVIDER", "LLM_MODEL", "REPORT_LLM_PROVIDER", "REPORT_LLM_MODEL", "PII_REDACTION"):
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)
    made: list[dict[str, Any]] = []
    monkeypatch.setattr(llm_routing, "build_llm_client", lambda route, **_: _Client(made, route))
    return made


def make(kind: str, fields: dict[str, str], default: bool = False) -> str:
    sid = reg.add_service(kind, kind, {"model": "m1", **fields})
    default and sync.set_default(sid)
    return sid


def cfg(**kw: Any) -> DetectorConfig:
    return DetectorConfig(llm_provider="openrouter", llm_model="m0", llm_timeout_ms=5000, call_language="nl", **kw)


def session(tmp_path: Path, choice: Any = None) -> Path:
    path = tmp_path / "sessions" / "20261101-100000"
    path.mkdir(parents=True)
    (path / "transcript.md").write_text("[00:01] Ik: We starten in januari.\n", encoding="utf-8")
    if choice is not None:
        (path / choice_mod.FILE_NAME).write_text(choice if isinstance(choice, str) else json.dumps(choice))
    return path


def summarise(path: Path, **kw: Any) -> dict[str, Any]:
    return rs.generate_summary(path, "short", detector_config=cfg(**kw))


def explicit(sid: str | None, tier: str | None) -> dict[str, Any]:
    return {"explicit": True, "id": sid, "tier": tier}


def test_not_explicit_and_old_recordings_use_the_default_at_the_time(tmp_path, calls, monkeypatch) -> None:
    default = make("openrouter", {}, default=True)
    old, new = session(tmp_path), session(tmp_path / "b", {"explicit": False})
    assert choice_mod.read_choice(old) is None and choice_mod.read_choice(new) == {"explicit": False}
    for path in (old, new):
        summarise(path)
    assert calls == [{"service": default, "model": "m0"}] * 2
    monkeypatch.setenv("REPORT_LLM_PROVIDER", "none")  # the per-task settings still apply when not explicit
    with pytest.raises(rs.SummaryNoServiceError):
        summarise(new)
    assert len(calls) == 2


def test_an_explicit_service_wins_over_a_per_task_provider_and_a_later_default(tmp_path, calls, monkeypatch) -> None:
    make("openrouter", {}, default=True)
    chosen = make("ollama", {"base_url": LOOP})
    monkeypatch.setenv("REPORT_LLM_PROVIDER", "openrouter")
    monkeypatch.setenv("REPORT_LLM_MODEL", "task-model")
    path = session(tmp_path, explicit(chosen, "local"))
    sync.set_default(make("openrouter", {}))  # the default changes after the start
    summarise(path)
    assert calls == [{"service": chosen, "model": "m1"}]


def test_a_stricter_tier_than_stored_still_works(tmp_path, calls) -> None:
    chosen = make("ollama", {"base_url": LOOP})
    summarise(session(tmp_path, explicit(chosen, "public")))
    assert calls == [{"service": chosen, "model": "m1"}]


def test_explicit_none_refuses_and_sends_nothing_even_with_a_default(tmp_path, calls) -> None:
    make("openrouter", {}, default=True)
    path = session(tmp_path, explicit(None, None))
    with pytest.raises(rs.SummaryNotSummarisedError):
        summarise(path)
    assert calls == [] and not (path / "summaries").exists()


def test_a_removed_service_refuses_and_the_default_of_the_same_tier_gets_nothing(tmp_path, calls) -> None:
    chosen = make("openrouter", {})
    make("openrouter", {}, default=True)
    path = session(tmp_path, explicit(chosen, "public"))
    reg.remove_service(chosen)
    with pytest.raises(rs.SummaryServiceUnavailableError):
        summarise(path)
    assert calls == []


def test_an_address_moved_from_loopback_to_public_refuses_without_naming_it(tmp_path, calls) -> None:
    chosen = make("ollama", {"base_url": LOOP})
    path = session(tmp_path, explicit(chosen, "local"))
    reg.update_service(chosen, {"base_url": PUBLIC})
    with pytest.raises(rs.SummaryServiceUnavailableError) as err:
        summarise(path)
    assert "example.com" not in str(err.value) and chosen not in str(err.value) and calls == []


def test_a_local_ceiling_refuses_a_public_chosen_service(tmp_path, calls) -> None:
    chosen = make("openrouter", {})
    path = session(tmp_path, explicit(chosen, "public"))
    with pytest.raises(rs.SummaryGenerationError):
        summarise(path, privacy="local")
    with pytest.raises(PrivacyGateError):
        resolve_llm("report", cfg(privacy="local"), recording_choice=choice_mod.read_choice(path))
    assert calls == []


def test_the_resolver_refuses_an_unknown_stored_tier(tmp_path, calls) -> None:
    chosen = make("ollama", {"base_url": LOOP})
    with pytest.raises(RecordingServiceUnavailableError):
        resolve_llm("report", cfg(), recording_choice=explicit(chosen, "bogus"))


@pytest.mark.parametrize("raw", ["{not json", "[]", '{"explicit": "yes"}', '{"explicit": true, "id": "x"}',
                                 '{"explicit": true, "id": "svc_x", "tier": "weird"}', '{"explicit": false, "id": 1}'])
def test_an_unreadable_stored_choice_refuses_the_summary(tmp_path, calls, raw) -> None:
    make("openrouter", {}, default=True)
    with pytest.raises(rs.SummaryServiceUnavailableError):
        summarise(session(tmp_path, raw))
    assert calls == []


def test_a_symlinked_choice_file_refuses(tmp_path, calls) -> None:
    make("openrouter", {}, default=True)
    path = session(tmp_path)
    (tmp_path / "elsewhere.json").write_text('{"explicit": false}', encoding="utf-8")
    (path / choice_mod.FILE_NAME).symlink_to(tmp_path / "elsewhere.json")
    with pytest.raises(rs.SummaryServiceUnavailableError):
        summarise(path)
    assert calls == []


def test_summary_failure_reasons_for_the_api() -> None:
    from oncue.notetaker.summaries_api import _failure_reason

    assert _failure_reason(rs.SummaryNotSummarisedError("x")) == "not_summarised"
    assert _failure_reason(rs.SummaryServiceUnavailableError("x")) == "service_unavailable"
