from fastapi.testclient import TestClient

from oncue.server.app import create_app
from oncue.server.recording import StartResult
from oncue.websocket import hub_api
from tests.test_autostart_api import _pending_monitor


def test_one_server_accepts_a_prompt_only_once(monkeypatch):
    monitor, starts = _pending_monitor(), []
    monitor._prompt_id = "p1"
    monkeypatch.setattr(hub_api, "get_active_monitor", lambda: monitor)
    app = create_app(port=8791)

    async def start(consent, prompt):
        starts.append((consent, prompt["prompt_id"]))
        return StartResult("started")

    monkeypatch.setattr(app.state.runtime, "start_for_prompt", start)
    monkeypatch.setattr(app.state.runtime, "start_refusal", lambda: None)  # model ready, first start done (#505)
    client = TestClient(app, base_url="http://127.0.0.1:8791", client=("127.0.0.1", 50000))
    client.headers["X-Sales-Copilot-Token"] = client.get("/api/v1/auth/session-token").json()["token"]
    for action, status in [("confirm", 200), ("confirm", 409), ("decline", 409)]:
        assert client.post(f"/api/autostart/{action}", json={"prompt_id": "p1", "layer": "notes"}).status_code == status
    assert starts == [((True, True), "p1")] and monitor.pending_prompt() is None
