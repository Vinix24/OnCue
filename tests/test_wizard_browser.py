"""Tests for the browser-served permissions wizard (W3)."""

from __future__ import annotations

import asyncio
import json
import os
from base64 import b64encode
from html.parser import HTMLParser
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest
import websockets
from dotenv import dotenv_values
from fastapi.testclient import TestClient

from oncue.core import ai_services, ai_services_sync
from oncue.websocket import hub, hub_wizard
from oncue.wizard.cli import _DOCTOR_STEP_DEFINITION, _PRO_STEP_DEFINITIONS
from oncue.wizard.serialize import get_step_descriptors
from oncue.wizard.state import WizardState, load_state, save_state
from oncue.wizard.steps import StepResult, WizardStep

# ---------------------------------------------------------------------------
# Serialization tests
# ---------------------------------------------------------------------------


def test_step_descriptors_include_core_pro_doctor(free_feature_policy: object) -> None:
    descriptors = get_step_descriptors(free_feature_policy)
    ids = [d["step_id"] for d in descriptors]
    assert ids == ["mic", "route", "model", "speed", "provider", "autostart", "calltap", "doctor"]


def test_step_descriptors_lock_pro_steps_for_free(free_feature_policy: object) -> None:
    descriptors = get_step_descriptors(free_feature_policy)
    by_id = {d["step_id"]: d for d in descriptors}
    assert by_id["mic"]["locked"] is False
    assert by_id["route"]["locked"] is False
    assert by_id["model"]["locked"] is False
    assert by_id["provider"]["locked"] is False
    assert by_id["autostart"]["locked"] is True
    assert by_id["calltap"]["locked"] is True
    assert by_id["doctor"]["locked"] is False


def test_step_descriptors_unlock_pro_steps_for_pro(pro_feature_policy: object) -> None:
    descriptors = get_step_descriptors(pro_feature_policy)
    by_id = {d["step_id"]: d for d in descriptors}
    assert by_id["autostart"]["locked"] is False
    assert by_id["calltap"]["locked"] is False
    assert by_id["autostart"]["active"] is True
    assert by_id["calltap"]["active"] is True


def test_step_descriptors_never_duplicate_definitions() -> None:
    """The descriptor list must derive from the same objects used by get_steps."""
    from oncue.wizard.cli import _CORE_STEP_DEFINITIONS

    descriptors = get_step_descriptors()
    source_ids = [s.step_id for s in (*_CORE_STEP_DEFINITIONS, *_PRO_STEP_DEFINITIONS, _DOCTOR_STEP_DEFINITION)]
    assert [d["step_id"] for d in descriptors] == source_ids


# ---------------------------------------------------------------------------
# HTTP API tests
# ---------------------------------------------------------------------------


def _patch_policy(monkeypatch: pytest.MonkeyPatch, policy: object) -> None:
    """Patch get_feature_policy in every module that imported it directly."""
    monkeypatch.setattr("oncue.auth.feature_policy.get_feature_policy", lambda: policy)
    monkeypatch.setattr("oncue.websocket.hub_wizard.get_feature_policy", lambda: policy)
    monkeypatch.setattr("oncue.wizard.serialize.get_feature_policy", lambda: policy)


def test_get_wizard_steps_endpoint(monkeypatch: pytest.MonkeyPatch, free_feature_policy: object) -> None:
    _patch_policy(monkeypatch, free_feature_policy)
    client = TestClient(hub.app)
    response = client.get("/api/v1/wizard/steps")
    assert response.status_code == 200
    data = response.json()
    assert data["tier"] == "free"
    assert [s["step_id"] for s in data["steps"]] == [
        "mic",
        "route",
        "model",
        "speed",
        "provider",
        "autostart",
        "calltap",
        "doctor",
    ]
    assert all("title" in s and "locked" in s and "active" in s for s in data["steps"])


def test_get_wizard_steps_endpoint_shows_unlocked_pro_for_pro(
    monkeypatch: pytest.MonkeyPatch, pro_feature_policy: object
) -> None:
    _patch_policy(monkeypatch, pro_feature_policy)
    client = TestClient(hub.app)
    response = client.get("/api/v1/wizard/steps")
    assert response.status_code == 200
    data = response.json()
    assert data["tier"] == "pro"
    autostart = next(s for s in data["steps"] if s["step_id"] == "autostart")
    calltap = next(s for s in data["steps"] if s["step_id"] == "calltap")
    assert autostart["locked"] is False
    assert calltap["locked"] is False
    assert autostart["active"] is True
    assert calltap["active"] is True


def test_get_wizard_state_endpoint(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    state_path = tmp_path / "wizard_state.json"
    save_state(WizardState(completed=["mic"], results={"mic": {"ok": True, "message": "ok"}}), state_path)
    monkeypatch.setattr("oncue.wizard.state.DEFAULT_STATE_PATH", state_path)

    client = TestClient(hub.app)
    response = client.get("/api/v1/wizard/state")
    assert response.status_code == 200
    data = response.json()
    assert data["completed"] == ["mic"]
    assert data["results"]["mic"]["ok"] is True


def test_restart_wizard_endpoint_requires_token(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SHUTDOWN_TOKEN", "test-shutdown-token-32-chars-ok!")
    client = TestClient(hub.app)

    response = client.post("/api/v1/wizard/restart")
    assert response.status_code == 401


def test_restart_wizard_endpoint_clears_state(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    authed_client: TestClient,
) -> None:
    state_path = tmp_path / "wizard_state.json"
    save_state(WizardState(completed=["mic"], results={"mic": {"ok": True}}), state_path)
    monkeypatch.setattr("oncue.wizard.state.DEFAULT_STATE_PATH", state_path)

    response = authed_client.post("/api/v1/wizard/restart")
    assert response.status_code == 200
    data = response.json()
    assert data["completed"] == []
    assert data["results"] == {}

    loaded = load_state(state_path)
    assert loaded.completed == []


def test_run_wizard_step_endpoint_runs_and_persists(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    authed_client: TestClient,
) -> None:
    state_path = tmp_path / "wizard_state.json"
    monkeypatch.setattr("oncue.wizard.state.DEFAULT_STATE_PATH", state_path)

    fake_step = WizardStep(
        step_id="route",
        title="Route",
        auto_detect=lambda: StepResult(ok=True, message="route OK"),
    )

    with patch("oncue.websocket.hub_wizard.get_steps", return_value=[fake_step]):
        response = authed_client.post("/api/v1/wizard/run/route")

    assert response.status_code == 200
    data = response.json()
    assert data["step_id"] == "route"
    assert data["ok"] is True
    assert "route OK" in data["message"]

    loaded = load_state(state_path)
    assert "route" in loaded.completed
    assert loaded.results["route"]["ok"] is True


def test_run_unknown_wizard_step_returns_error(authed_client: TestClient) -> None:
    with patch("oncue.websocket.hub_wizard.get_steps", return_value=[]):
        response = authed_client.post("/api/v1/wizard/run/no-such-step")

    assert response.status_code == 200
    data = response.json()
    assert data["ok"] is False
    assert "Onbekende" in data["message"]


def test_run_wizard_step_endpoint_stops_on_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    authed_client: TestClient,
) -> None:
    state_path = tmp_path / "wizard_state.json"
    monkeypatch.setattr("oncue.wizard.state.DEFAULT_STATE_PATH", state_path)

    fake_step = WizardStep(
        step_id="mic",
        title="Microfoon",
        auto_detect=lambda: StepResult(ok=False, message="no mic"),
        needs_meter=True,
        proof=lambda **kwargs: StepResult(ok=True, message="proof should not run"),
    )

    with patch("oncue.websocket.hub_wizard.get_steps", return_value=[fake_step]):
        response = authed_client.post("/api/v1/wizard/run/mic")

    assert response.status_code == 200
    data = response.json()
    assert data["ok"] is False
    assert data["message"] == "no mic"

    loaded = load_state(state_path)
    assert "mic" in loaded.completed
    assert loaded.results["mic"]["ok"] is False


# ---------------------------------------------------------------------------
# WebSocket meter tests
# ---------------------------------------------------------------------------


async def test_run_mic_step_streams_meter_samples(
    running_hub: int,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The mic proof forwards dBFS samples to /ws/wizard while it runs."""

    state_path = tmp_path / "wizard_state.json"
    monkeypatch.setattr("oncue.wizard.state.DEFAULT_STATE_PATH", state_path)
    monkeypatch.setenv("SHUTDOWN_TOKEN", "test-shutdown-token-32-chars-ok!")

    from oncue.websocket.hub_auth import get_hub_token

    def _fake_proof(*, emitter=None, **kwargs):
        if emitter is not None:
            emitter(-30.0)
            emitter(-12.5)
        return StepResult(ok=True, message="mic proof OK", details={"peak_db": -12.5})

    fake_step = WizardStep(
        step_id="mic",
        title="Microfoon",
        auto_detect=lambda: StepResult(ok=True, message="mic detected"),
        needs_meter=True,
        proof=_fake_proof,
    )

    base_url = f"http://127.0.0.1:{running_hub}"
    ws_uri = f"ws://127.0.0.1:{running_hub}/ws/wizard"
    token = get_hub_token()
    credentials = b64encode(f"token:{token}".encode()).decode()

    with patch("oncue.websocket.hub_wizard.get_steps", return_value=[fake_step]):
        async with websockets.connect(
            ws_uri,
            origin="http://localhost:8760",
            additional_headers={"authorization": f"Basic {credentials}"},
        ) as ws:
            async with httpx.AsyncClient() as client:
                response = await client.post(
                    f"{base_url}/api/v1/wizard/run/mic",
                    headers={"X-Sales-Copilot-Token": token},
                )

            samples: list[dict] = []
            for _ in range(5):
                try:
                    raw = await asyncio.wait_for(ws.recv(), timeout=2.0)
                    payload = json.loads(raw)
                    if payload.get("type") == "meter":
                        samples.append(payload)
                except TimeoutError:
                    break

    assert response.status_code == 200
    data = response.json()
    assert data["ok"] is True
    assert "mic proof OK" in data["message"]

    assert len(samples) >= 2
    assert samples[0]["dbfs"] == -30.0
    assert samples[1]["dbfs"] == -12.5


# ---------------------------------------------------------------------------
# Doctor / resume tests
# ---------------------------------------------------------------------------


def test_doctor_step_reuses_persisted_results(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    authed_client: TestClient,
) -> None:
    state_path = tmp_path / "wizard_state.json"
    monkeypatch.setenv("WIZARD_STATE_PATH", str(state_path))

    save_state(
        WizardState(
            completed=["mic", "route"],
            results={
                "mic": {"ok": True, "message": "mic ok"},
                "route": {"ok": True, "message": "route ok"},
            },
        ),
        state_path,
    )

    detector_calls: list[str] = []

    def _make_detector(step_id: str):
        def _detect() -> StepResult:
            detector_calls.append(step_id)
            return StepResult(ok=True, message=f"{step_id} live")

        return _detect

    steps = [
        WizardStep(step_id="mic", title="Microfoon", auto_detect=_make_detector("mic")),
        WizardStep(step_id="route", title="Route", auto_detect=_make_detector("route")),
        WizardStep(
            step_id="doctor",
            title="Doctor",
            auto_detect=lambda results, steps, detectors: StepResult(
                ok=True,
                message=f"doctor saw {sorted(results)} and re-ran {detector_calls}",
            ),
        ),
    ]

    with patch("oncue.websocket.hub_wizard.get_steps", return_value=steps):
        response = authed_client.post("/api/v1/wizard/run/doctor")

    assert response.status_code == 200
    data = response.json()
    assert data["ok"] is True
    assert "doctor saw" in data["message"]


# ---------------------------------------------------------------------------
# Provider key through the AI services register (real .env and register in tmp)
# ---------------------------------------------------------------------------

_NAMES = "LLM_PROVIDER LLM_MODEL OPENROUTER_API_KEY GEMINI_API_KEY GROQ_API_KEY GOOGLE_API_KEY".split()
_NAMES += "GCP_PROJECT GCP_LOCATION".split()
_NAMES += "AZURE_OPENAI_ENDPOINT AZURE_OPENAI_API_KEY AZURE_OPENAI_API_VERSION OLLAMA_BASE_URL".split()
_KEY = "-".join(["synthetic", "value", "123456"])


@pytest.fixture
def reg_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    from oncue.core import ai_services

    path = tmp_path / ".env"
    path.write_text("OTHER=1\n", encoding="utf-8")
    monkeypatch.setattr("oncue.core.env_writer._default_env_path", lambda: path)
    monkeypatch.setattr("oncue.core.env_writer._default_example_path", lambda: tmp_path / ".env.example")
    monkeypatch.setattr(ai_services, "_path", lambda: tmp_path / "ai_services.json")
    for name in _NAMES:
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)
    return path


def _seed(env: Path, kind: str = "gemini", **extra: str) -> str:
    """Register with one default service of ``kind``, built by the real migration."""
    values = {"LLM_PROVIDER": kind, "LLM_MODEL": "m-seed", **extra}
    env.write_text(env.read_text() + "".join(f"{k}={v}\n" for k, v in values.items()), encoding="utf-8")
    for k, v in values.items():
        os.environ[k] = v
    assert ai_services_sync.migrate_from_env()
    return ai_services.load()["default"]


def _save(value: str, provider: str | None = None) -> dict:
    return asyncio.run(hub_wizard.save_provider_key(value, provider=provider))


def test_another_kind_adds_and_defaults_a_service_and_mirrors_it(reg_env: Path) -> None:
    old = _seed(reg_env)
    result = _save(_KEY, "openrouter")
    data = ai_services.load()
    new = next(s for s in data["services"] if s["id"] == data["default"])
    assert result["reason"] == "saved" and result["provider"] == "openrouter" and result["model"] == new["model"]
    assert new["id"] != old and (new["kind"], new["label"], len(data["services"])) == ("openrouter", "OpenRouter", 2)
    values = dotenv_values(reg_env)
    assert (values["LLM_PROVIDER"], values["LLM_MODEL"]) == ("openrouter", "anthropic/claude-haiku-4.5")
    assert values["OPENROUTER_API_KEY"] == _KEY and values[f"ONCUE_SERVICE_{new['id'].upper()}_KEY"] == _KEY
    assert values["OTHER"] == "1" and hub_wizard.provider_options()["key_present"] is True


def test_same_kind_updates_only_the_default_and_never_a_second_service(reg_env: Path) -> None:
    first = _seed(reg_env, "openrouter", OPENROUTER_API_KEY="old-key-000000")
    second = ai_services_sync.transact(
        lambda d: ai_services.add_offered_service(d, "openrouter", "other", {"model": "m2"}), "second-key-0000"
    )
    ai_services_sync.set_default(first)
    before = ai_services.load()
    assert _save(_KEY, "openrouter")["model"] == "m-seed" and _save(_KEY)["reason"] == "saved"
    values = dotenv_values(reg_env)
    assert ai_services.load() == before and values["OPENROUTER_API_KEY"] == _KEY
    assert values[f"ONCUE_SERVICE_{first.upper()}_KEY"] == _KEY
    assert values[f"ONCUE_SERVICE_{second.upper()}_KEY"] == "second-key-0000"


@pytest.mark.parametrize(
    ("provider", "reason", "text"),
    [("azure", "endpoint_required", "AZURE_OPENAI_ENDPOINT"), ("vertex", "project_required", "GCP_PROJECT")],
)
def test_azure_without_endpoint_and_vertex_without_project_are_refused(
    reg_env: Path, provider: str, reason: str, text: str
) -> None:
    _seed(reg_env, "openrouter")
    before_env, before_reg = reg_env.read_text(), ai_services.load()
    result = _save(_KEY, provider)
    assert result["status"] == 400 and result["reason"] == reason and text in result["message"]
    assert reg_env.read_text() == before_env and ai_services.load() == before_reg


def test_new_services_take_env_fields_with_build_client_defaults(reg_env: Path) -> None:
    _seed(reg_env, "openrouter", AZURE_OPENAI_ENDPOINT="https://tenant.example.com", GCP_PROJECT="proj-synthetic")
    assert _save(_KEY, "azure")["ok"] and _save(_KEY, "vertex")["ok"]
    assert _save("", "ollama")["reason"] == "no_key_needed"
    by_kind = {s["kind"]: s for s in ai_services.load()["services"]}
    azure, vertex = by_kind["azure"], by_kind["vertex"]
    assert (azure["endpoint"], azure["api_version"]) == ("https://tenant.example.com", "2024-10-21")
    assert (vertex["project"], vertex["location"]) == ("proj-synthetic", "europe-west4")
    assert by_kind["ollama"]["base_url"] == "http://localhost:11434/v1"


def test_migration_only_kinds_cannot_be_added_but_a_default_keeps_its_key_update(
    reg_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed(reg_env, "openrouter")
    before = (reg_env.read_text(), ai_services.load())
    assert _save(_KEY, "openai")["reason"] == "no_default_model"
    monkeypatch.setattr(hub_wizard, "_default_model", lambda provider: "some-model")
    for kind in ("groq", "gemini", "openai"):
        result = _save(_KEY, kind)
        assert result["status"] == 400 and result["reason"] == "provider_not_offered"
    assert (reg_env.read_text(), ai_services.load()) == before
    ai_services_sync.transact(lambda d: d.update(default=ai_services.add_migrated_service(
        d, "groq", "Groq", {"model": "g"})) or d["default"])
    assert _save(_KEY, "groq")["ok"] is True


def test_no_or_corrupt_register_gives_409_and_writes_nothing(reg_env: Path) -> None:
    before = reg_env.read_text()
    for provider in ("openrouter", "ollama"):
        result = _save(_KEY, provider)
        assert result["status"] == 409 and result["reason"] == "register_unavailable"
        assert reg_env.read_text() == before and not ai_services._path().exists()
    ai_services._path().write_text("{not json", encoding="utf-8")
    assert _save(_KEY, "openrouter")["reason"] == "register_unavailable"
    assert ai_services._path().read_text() == "{not json" and reg_env.read_text() == before


def test_a_failed_register_write_keeps_env_and_register_in_agreement_and_leaks_no_key(
    reg_env: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _seed(reg_env, "gemini", GEMINI_API_KEY="gem-key-000000")
    before_reg, before_env = ai_services.load(), reg_env.read_text()

    def boom(data: dict) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(ai_services, "_write", boom)
    with caplog.at_level("DEBUG"):
        result = _save(_KEY, "openrouter")
    assert (result["status"], result["reason"], result["provider"]) == (500, "save_failed", "gemini")
    assert ai_services.load() == before_reg and reg_env.read_text() == before_env
    assert _KEY not in caplog.text and _KEY not in str(result)


# ---------------------------------------------------------------------------
# Provider picker: offer only the providers config/llm_models.yaml can set up
# ---------------------------------------------------------------------------


def test_provider_choices_are_the_providers_in_the_models_config() -> None:
    from oncue.core.config import load_yaml
    from oncue.core.paths import resolve_app_path
    from oncue.websocket import hub_wizard

    providers = load_yaml(resolve_app_path("config/llm_models.yaml"))["providers"]
    with_models = [name for name, entry in providers.items() if entry.get("models")]
    assert [choice["id"] for choice in hub_wizard.provider_choices()] == with_models


def test_a_provider_outside_the_config_is_not_offered_but_still_loads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from oncue.websocket import hub_wizard

    monkeypatch.setattr(hub_wizard, "_configured_provider", lambda: "openai")
    monkeypatch.setattr(hub_wizard, "read_env_value", lambda name: None)

    picker = hub_wizard.provider_options()

    # The existing .env keeps working, but no option matches, so the select
    # shows nothing selected and .env is never rewritten.
    assert picker["provider"] == "openai"
    assert "openai" not in [option["id"] for option in picker["options"]]


# ---------------------------------------------------------------------------
# Browser page structure test
# ---------------------------------------------------------------------------


_WIZARD_HTML = Path(__file__).parent.parent / "dashboard" / "wizard" / "index.html"


class _ElementFinder(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.elements: dict[str, dict[str, str | None]] = {}

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attrs_dict = dict(attrs)
        el_id = attrs_dict.get("id")
        if el_id:
            self.elements[el_id] = {"tag": tag, **attrs_dict}


def test_wizard_page_has_required_mount_points() -> None:
    parser = _ElementFinder()
    parser.feed(_WIZARD_HTML.read_text(encoding="utf-8"))

    assert "wizard-steps" in parser.elements, "wizard-steps mount point missing"
    assert "tier-badge" in parser.elements, "tier-badge missing"
    assert "restart-btn" in parser.elements, "restart button missing"
    assert parser.elements["restart-btn"].get("type") == "button"


def test_wizard_page_loads_vanilla_stylesheets() -> None:
    text = _WIZARD_HTML.read_text(encoding="utf-8")
    assert "dashboard.css" in text
    assert "wizard.css" in text
    assert "wizard.js" not in text, "page must be self-contained vanilla HTML/CSS/JS"
