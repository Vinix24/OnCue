"""The Live coach toggle in the pages, the demo without a recording, and the status fields (plan een-server, P6d)."""

from __future__ import annotations

import asyncio
import json
import re
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from oncue.audio.recorder_engine import EngineSnapshot
from oncue.server.coach import AttachResult
from oncue.server.layer_policy import Refused
from oncue.server.lifecycle import ServerRuntime
from oncue.server.recording import RecordingController
from oncue.server.state import AppState, coach_status
from oncue.websocket import hub_api, hub_core
from tests.test_notetaker_router import _client as _router_client
from tests.test_notetaker_router import _state

REPO = Path(__file__).resolve().parent.parent
DASHBOARD = REPO / "dashboard"
TOGGLE_JS = DASHBOARD / "js" / "coach-toggle.js"
SWITCH_WORDS = ("switch-to-dashboard", "switch-to-transcription", "switch-route.js", "switch_timeout", "waitForRoute")


def _client(tmp_path: Path, runtime: ServerRuntime | None = None) -> tuple[TestClient, ServerRuntime]:
    runtime = runtime or ServerRuntime(AppState(), tmp_path, "audiotee")
    state = _state(
        tmp_path,
        sessions_dir=lambda: tmp_path,
        state_message=runtime.state_message,
        app_state=runtime.state,
        controller=runtime.controller,
        handle_start=runtime.handle_start,
        handle_consent=runtime.handle_consent,
    )
    return _router_client(state), runtime


def test_served_pages_use_the_coach_endpoints_and_no_switch_endpoint(tmp_path) -> None:
    client, _runtime = _client(tmp_path)
    for path in ("/", "/record", "/js/coach-toggle.js", "/js/app-menu.js"):
        body = client.get(path).text
        assert not [word for word in SWITCH_WORDS if word in body], path
    assert 'src="/js/coach-toggle.js"' in client.get("/").text
    assert "OnCueCoachToggle.init" in client.get("/").text
    served = client.get("/js/coach-toggle.js").text
    assert "/api/coach/on" in served and "/api/coach/off" in served
    index = (DASHBOARD / "index.html").read_text(encoding="utf-8")
    assert "js/coach-toggle.js" in index and not [word for word in SWITCH_WORDS if word in index]
    assert not (DASHBOARD / "js" / "switch-route.js").exists()


def test_the_dashboard_notetaker_button_only_calls_coach_off() -> None:
    index = (DASHBOARD / "index.html").read_text(encoding="utf-8")
    assert re.search(r'mode: "off"', index) and 'getElementById("transcription-btn")' in index
    source = TOGGLE_JS.read_text(encoding="utf-8")
    assert 'mode === "toggle" && !coach.on && !coach.armed' in source


NODE = shutil.which("node")


def _run_toggle(mode: str, coach: dict | None, click: bool = False, refuse: str | None = None) -> dict:
    """Run the real coach-toggle.js against a stub DOM; returns what it rendered and which URLs it posted."""
    script = f"""
const fs = require("fs");
const posts = [];
const listeners = {{}};
const button = {{ hidden: true, disabled: false, textContent: "",
  addEventListener: (n, f) => {{ listeners[n] = f; }} }};
const status = {{ hidden: true, textContent: "", classList: {{ toggle() {{}} }} }};
global.window = {{ __configPromise: Promise.resolve({json.dumps({} if coach is None else {"coach": coach})}),
  copilotAuthReady: Promise.resolve(),
  addEventListener() {{}}, dispatchEvent() {{}}, location: {{ assign: (u) => posts.push("assign " + u) }} }};
global.CustomEvent = function () {{}};
global.fetch = async (url, opts) => {{
  if (opts && opts.method === "POST") posts.push(url);
  const refuse = {json.dumps(refuse)};
  if (refuse && opts && opts.method === "POST") return {{ ok: false, json: async () => ({{ detail: refuse }}) }};
  return {{ ok: true, json: async () => ({{ coach: {json.dumps(coach)} }}) }};
}};
eval(fs.readFileSync({json.dumps(str(TOGGLE_JS))}, "utf8"));
const tr = (k) => ({{ live_coach_button: "Live coach", coach_button_on: "Live coach: on",
  coach_waiting: "Live coach on, waiting for a recording" }})[k] || k;
(async () => {{
  await window.OnCueCoachToggle.init({{ button, status, tr, mode: {json.dumps(mode)} }});
  if ({json.dumps(click)}) {{ await listeners.click(); }}
  console.log(JSON.stringify({{ label: button.textContent, hidden: button.hidden,
    status: status.textContent, posts }}));
}})();
"""
    done = subprocess.run([NODE, "-e", script], capture_output=True, text=True, timeout=30, check=False)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout.strip().splitlines()[-1])


needs_node = pytest.mark.skipif(NODE is None, reason="node is not installed")


@needs_node
def test_armed_but_not_on_renders_the_waiting_text() -> None:
    out = _run_toggle("toggle", {"on": False, "armed": True, "session": None})
    assert out["status"] == "Live coach on, waiting for a recording" and out["label"] == "Live coach: on"
    assert out["hidden"] is False and out["posts"] == []


@needs_node
@pytest.mark.parametrize(
    ("mode", "coach", "posts"),
    [
        ("toggle", {"on": False, "armed": False, "session": None}, ["/api/coach/on", "assign /dashboard/"]),
        ("toggle", {"on": True, "armed": False, "session": "s1"}, ["/api/coach/off"]),
        ("toggle", {"on": False, "armed": True, "session": None}, ["/api/coach/off"]),
        ("off", {"on": True, "armed": False, "session": "s1"}, ["/api/coach/off", "assign /record"]),
    ],
)
def test_the_library_button_turns_on_and_the_dashboard_button_only_turns_off(mode, coach, posts) -> None:
    assert _run_toggle(mode, coach, click=True)["posts"] == posts


@needs_node
def test_a_refused_switch_on_stays_in_the_library_with_the_reason() -> None:
    out = _run_toggle("toggle", {"on": False, "armed": False}, click=True, refuse="model_downloading")
    assert out["posts"] == ["/api/coach/on"] and out["status"] == "coach_failed"


@needs_node
def test_a_route_without_coach_in_its_config_shows_no_button() -> None:
    assert _run_toggle("toggle", None)["hidden"] is True


def test_status_and_state_message_carry_coach_and_silence_prompt(tmp_path) -> None:
    client, runtime = _client(tmp_path)
    runtime.state.coach.session, runtime.state.coach.armed = "s1", True
    status = client.get("/status").json()
    assert (
        status["coach"] == {"on": True, "armed": True, "session": "s1", "arm_reason": None}
        and status["silence_prompt"] is None
    )
    message = runtime.state_message()
    assert message["coach"] == status["coach"] and message["silence_prompt"] is None
    assert coach_status(AppState()) == {"on": False, "armed": False, "session": None, "arm_reason": None}


def test_phase_stays_a_value_the_quit_plan_knows(tmp_path) -> None:
    swift = (REPO / "native/oncue-bar/Sources/OnCueBarCore/QuitPlan.swift").read_text(encoding="utf-8")
    known = set(re.findall(r'"([a-z]+)"', swift[swift.index("switch status.phase") :]))
    _client_, runtime = _client(tmp_path)
    seen = {runtime.state_message()["phase"]}
    for latest in (
        {"session": "s", "status": "ready", "reason": None},
        {"session": None, "status": "failed", "reason": "x"},
    ):
        runtime.state.transcription.latest = latest
        seen.add(runtime.state_message()["phase"])
    runtime.state.recording.engine = SimpleNamespace(
        snapshot=lambda: EngineSnapshot(recording=True, elapsed_s=1.0, directory=None, streams=[]), markers=[]
    )
    seen.add(runtime.state_message()["phase"])
    assert seen == {"idle", "ready", "failed", "recording"} and seen <= known


class _FakeCoach:
    def __init__(self, result) -> None:
        self.result, self.calls = result, []
        self.session_id = None

    async def enable(self, *args, **kwargs):
        self.calls.append(kwargs)
        if self.session_id is not None:
            return Refused("already_on")
        if isinstance(self.result, AttachResult):
            self.session_id = kwargs["session_id"]
        return self.result

    async def detach(self, off_reason: str) -> bool:
        self.session_id = None
        return True


class _FakePlayer:
    is_alive = False  # a replay that has finished

    def __init__(self, **_kwargs) -> None:
        self.start = self.stop = lambda: None


def _sample_request(coach):
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(coach=coach)))


def test_sample_aha_enables_the_layer_without_audio_and_never_starts_a_recording(monkeypatch) -> None:
    async def forbidden(*_args, **_kwargs):
        raise AssertionError("the demo must not start a recording")

    monkeypatch.setattr(RecordingController, "start", forbidden)
    monkeypatch.setattr(hub_api, "SampleAhaPlayer", _FakePlayer)
    coach = _FakeCoach(AttachResult(True))
    response = asyncio.run(hub_api.sample_aha_start_api(_sample_request(coach), None))
    assert response.status_code == 200
    assert len(coach.calls) == 1
    assert coach.calls[0]["attach_audio"] is False and coach.calls[0]["session_id"] == hub_api.SAMPLE_SESSION_ID
    asyncio.run(hub_api.sample_aha_stop_api(_sample_request(coach)))


def test_a_demo_that_ends_through_end_call_frees_the_layer_for_the_next_one(monkeypatch) -> None:
    monkeypatch.setattr(hub_api, "SampleAhaPlayer", _FakePlayer)
    coach = _FakeCoach(AttachResult(True))
    request = _sample_request(coach)
    assert asyncio.run(hub_api.sample_aha_start_api(request, None)).status_code == 200
    asyncio.run(hub_api.end_call_api(request))
    assert coach.session_id is None
    assert asyncio.run(hub_api.sample_aha_start_api(request, None)).status_code == 200
    asyncio.run(hub_api.sample_aha_stop_api(request))
    assert [c["session_id"] for c in coach.calls] == [hub_api.SAMPLE_SESSION_ID] * 2


def test_a_refused_demo_leaves_no_call_behind(monkeypatch) -> None:
    monkeypatch.setattr(hub_api, "SampleAhaPlayer", _FakePlayer)
    coach = _FakeCoach(Refused("model_downloading"))
    with pytest.raises(HTTPException) as refused:
        asyncio.run(hub_api.sample_aha_start_api(_sample_request(coach), None))
    assert refused.value.status_code == 403 and refused.value.detail == "model_downloading"
    assert hub_core.call_active() is False and hub_api._sample_player is None


def test_enable_without_audio_runs_the_layer_with_no_subscription_and_detach_clears_it(tmp_path) -> None:
    from tests.test_coach_enable import _enable, _policy, _wire

    engine, state, coach, sessions, _w, audit = _wire(tmp_path, _policy())

    async def run() -> None:
        result = await _enable(coach, session_id="sample-aha", attach_audio=False)
        assert result.ok and coach.session_id == "sample-aha" and state.coach.session == "sample-aha"
        await asyncio.sleep(0)
        assert sessions[0].audio == {} and engine.bus._subscribers == []
        assert state.recording.coached is False and engine.auto_stop_enabled
        assert coach_status(state)["on"] is True
        assert await coach.detach(off_reason="sample_stopped")

    asyncio.run(run())
    assert state.coach.session is None and coach_status(state)["on"] is False
    assert [r["event_type"] for r in audit] == ["coach_layer_on", "coach_layer_off"]


def test_the_recorder_page_shows_the_armed_state_from_the_ws_state() -> None:
    html = (DASHBOARD / "recorder.html").read_text(encoding="utf-8")
    assert 'id="coach-armed"' in html
    assert "msg.coach.armed && !msg.coach.on" in html and 'window.t("library.coach_waiting")' in html
