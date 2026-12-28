"""The dashboard's Start Call on the one server starts, or joins, a coached recording (rows 3, 4 and 6)."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from oncue.audio.recording_bus import RecordingBus
from oncue.server import lifecycle
from oncue.websocket import hub_core
from oncue.websocket.hub_auth import require_token
from tests.one_server import BASE, FakeEngine, build_one_server
from tests.test_coach_enable import _policy


class BusEngine(FakeEngine):
    starts = 0

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self.bus, self.auto_stop_enabled = RecordingBus(), True

    def start(self):
        BusEngine.starts += 1
        return super().start()

    def set_auto_stop_enabled(self, enabled: bool) -> None:
        self.auto_stop_enabled = enabled


@pytest.fixture
def app(tmp_path, monkeypatch):
    rs = build_one_server(tmp_path, monkeypatch)
    monkeypatch.setattr(lifecycle, "RecorderEngine", BusEngine)
    monkeypatch.setattr(BusEngine, "starts", 0)
    rs.app.dependency_overrides[require_token] = lambda: None
    coach = rs.app.state.coach
    rs.layers = []

    async def run_layer(session) -> None:
        rs.layers.append(session.call_config)
        await session.stop_event.wait()

    async def run_report(_session, stop, _directory, _spans, ended) -> None:
        await stop.wait()
        ended.set()

    coach._run_layer, coach._run_report, coach._policy = run_layer, run_report, _policy()
    hub_core.reset_config_state()
    with TestClient(rs.app, base_url=BASE, client=("127.0.0.1", 50000)) as client:
        rs.client, rs.coach = client, coach
        yield rs
    hub_core.reset_config_state()


def _start_call(app, preset: str = "coach", **extra):
    return app.client.post("/api/start-call", json={"config": {"preset_name": preset, **extra}})


def _arm_from_library(app) -> None:
    body = {"config": {"preset_name": "sales"}}
    assert app.client.post("/api/coach/on", json=body, headers={"origin": BASE}).is_success


def test_with_no_recording_it_starts_one_with_the_coach_and_the_posted_preset(app) -> None:
    assert _start_call(app).json() == {"status": "ok"}
    assert BusEngine.starts == 1 and app.coach.attached and app.state.recording.engine is not None
    assert hub_core.get_latest_config()["preset_name"] == "coach"
    assert [layer.preset_name for layer in app.layers] == ["coach"]


def test_on_a_running_recording_it_attaches_and_a_second_call_changes_nothing(app) -> None:
    app.client.portal.call(app.runtime.start_recording, None)
    engine = app.state.recording.engine
    assert _start_call(app).status_code == 200
    session = app.coach.session_id
    assert _start_call(app).json() == {"status": "ok"}
    assert BusEngine.starts == 1 and app.state.recording.engine is engine
    assert app.coach.session_id == session and len(app.layers) == 1


def test_a_new_preset_reaches_the_layer_but_another_privacy_choice_is_refused(app) -> None:
    _start_call(app)
    assert _start_call(app, "sales").status_code == 200
    assert [layer.preset_name for layer in app.layers] == ["coach", "sales"] and BusEngine.starts == 1
    refused = _start_call(app, "sales", privacy="local", llm={"provider": "ollama"})
    assert (refused.status_code, refused.json()["detail"]) == (409, "coach_settings_locked")
    assert app.coach.attached and "privacy" not in app.coach.config and len(app.layers) == 2


def test_another_transcription_service_is_refused_and_the_same_one_is_accepted(app, monkeypatch) -> None:
    monkeypatch.setenv("TRANSCRIPTION_ENGINE", "direct")
    monkeypatch.setenv("TRANSCRIPTION_BACKEND", "whisper.cpp")
    _start_call(app)
    running = app.coach.config
    refused = _start_call(app, "sales", transcript={"backend": "groq"})
    assert (refused.status_code, refused.json()["detail"]) == (409, "coach_settings_locked")
    assert app.coach.attached and app.coach.config == running and len(app.layers) == 1
    assert _start_call(app, "sales", transcript={"backend": "whisper.cpp"}).status_code == 200
    assert [layer.preset_name for layer in app.layers] == ["coach", "sales"]


def test_the_dashboard_config_replaces_the_one_armed_from_the_library(app) -> None:
    _arm_from_library(app)
    assert _start_call(app).status_code == 200
    assert [layer.preset_name for layer in app.layers] == ["coach"]


def test_record_with_an_armed_coach_tells_the_dashboard(app) -> None:
    _arm_from_library(app)
    app.client.portal.call(app.runtime.start_recording, None)
    assert app.coach.attached and hub_core.get_latest_config() == {"preset_name": "sales"}


@pytest.mark.parametrize("refusal", ["privacy_ceiling", "consent_required"])
def test_a_refusal_starts_nothing_and_names_the_reason(app, monkeypatch, refusal) -> None:
    if refusal == "privacy_ceiling":
        def above(_config):
            raise ValueError("above the ceiling")

        app.coach._policy = _policy(ceiling=above)
    else:
        monkeypatch.setenv("CONSENT_TIER", "strict")
    response = _start_call(app)
    assert response.status_code >= 400 and response.json()["detail"] == refusal
    assert BusEngine.starts == 0 and app.state.recording.engine is None
    assert not app.coach.attached and not app.state.coach.armed and hub_core.get_latest_config() is None
