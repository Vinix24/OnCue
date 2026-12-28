"""The server starts on the default Windows install, which has no ``instructor`` (detector extra)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent

# ``sys.modules["instructor"] = None`` is how Python itself records "this package is absent":
# ``import instructor`` raises ImportError and ``find_spec`` returns None.
BLOCK = 'import sys\nsys.modules["instructor"] = None\n'


def _run(code: str) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "PYTHONPATH": str(REPO / "src")}
    return subprocess.run(
        [sys.executable, "-c", BLOCK + textwrap.dedent(code)],
        capture_output=True,
        text=True,
        env=env,
        cwd=REPO,
        timeout=120,
    )


def test_app_builds_without_instructor_and_reports_coach_unavailable() -> None:
    result = _run(
        """
        import json
        from oncue.server.app import LIVE_COACH_INSTALLED, create_app
        from oncue.server.state import coach_status, get_state
        app = create_app()
        paths = sorted(getattr(route, "path", "") for route in app.routes)
        print(json.dumps({
            "installed": LIVE_COACH_INSTALLED,
            "coach_api": [p for p in paths if p.startswith("/api/coach")],
            "has_state_coach": hasattr(app.state, "coach"),
            "has_runtime": hasattr(app.state, "runtime"),
            "status": coach_status(get_state()),
            "coach_modules": [m for m in ("oncue.server.coach", "oncue.core.llm_client") if m in sys.modules],
        }))
        """,
    )
    assert result.returncode == 0, result.stderr
    out = json.loads(result.stdout.strip().splitlines()[-1])
    assert out["installed"] is False
    assert out["coach_api"] == ["/api/coach/off", "/api/coach/on"]
    assert out["has_state_coach"] is True and out["has_runtime"] is True
    assert out["status"]["on"] is False and out["status"]["available"] is False
    assert out["coach_modules"] == ["oncue.server.coach"]


def test_coach_status_available_key_only_when_unavailable() -> None:
    from oncue.server.state import AppState, coach_status

    assert "available" not in coach_status(AppState())
    assert coach_status(AppState(coach_available=False))["available"] is False


def test_import_smoke_skips_only_extra_modules_and_never_the_app() -> None:
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            BLOCK + "import runpy; runpy.run_path('scripts/windows_import_smoke.py', run_name='__main__')",
        ],
        capture_output=True,
        text=True,
        env={**os.environ, "PYTHONPATH": str(REPO / "src")},
        cwd=REPO,
        timeout=300,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "skip oncue.core.llm_client: needs extra detector" in result.stdout
    assert "skip oncue.server.coach" not in result.stdout
    assert "skip oncue.server.app" not in result.stdout


def test_smoke_script_lists_keep_the_app_off_the_skip_lists() -> None:
    sys.path.insert(0, str(REPO / "scripts"))
    try:
        import windows_import_smoke as smoke
    finally:
        sys.path.remove(str(REPO / "scripts"))
    assert "oncue.server.app" not in smoke.SKIP and "oncue.server.app" not in smoke.NEEDS_EXTRA
    assert smoke.extra_missing("oncue.server.app") is None
    assert "oncue.server.coach" not in smoke.NEEDS_EXTRA and "oncue.server.coach_routes" not in smoke.NEEDS_EXTRA
    assert smoke.extra_missing("oncue.core.llm_client") in (None, "needs extra detector (instructor is not installed)")
    with pytest.raises(KeyError):
        smoke.NEEDS_EXTRA["oncue.notetaker.api"]


def test_coach_modules_import_without_instructor() -> None:
    result = _run(
        """
        import sys
        import oncue.server.coach, oncue.server.coach_routes
        print("instructor" in sys.modules and sys.modules["instructor"] is not None)
        print("oncue.core.llm_client" in sys.modules)
        """,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.split() == ["False", "False"]


_PROMPT_SCRIPT = """
import json
from fastapi.testclient import TestClient
from oncue.core.autostart_monitor import set_active_monitor
from oncue.server.app import create_app

TOKEN = "test-shutdown-token-32-chars-ok!"
os.environ["SHUTDOWN_TOKEN"] = TOKEN


class Monitor:
    on_consent_resolved = None

    def __init__(self):
        self.confirmed = []
        self.declined = []

    def pending_prompt(self):
        return {"prompt_id": "p1", "source": "video"}

    def withdraw_pending(self):
        return None

    def confirm_consent(self, prompt_id):
        self.confirmed.append(prompt_id)
        return True

    def decline_consent(self, prompt_id):
        self.declined.append(prompt_id)
        return True

    def notify_call_ended(self):
        return None


class Started:
    ok = True
    reason = None
    status = "started"


app = create_app()
runtime = app.state.runtime
starts = []


async def start_for_prompt(consent, fields):
    starts.append(fields)
    return Started()


runtime.start_for_prompt = start_for_prompt
runtime.start_refusal = lambda: None
monitor = Monitor()
set_active_monitor(monitor)
client = TestClient(
    app, base_url="http://127.0.0.1:8760", client=("127.0.0.1", 50000), headers={"X-Sales-Copilot-Token": TOKEN}
)
out = {}
"""


def _prompt_run(body: str) -> dict:
    result = _run("import os\n" + _PROMPT_SCRIPT + textwrap.dedent(body) + "\nprint(json.dumps(out))\n")
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout.strip().splitlines()[-1])


def test_prompt_answer_notes_starts_the_notetaker_without_instructor() -> None:
    out = _prompt_run(
        """
        response = client.post("/api/autostart/confirm", json={"prompt_id": "p1", "layer": "notes"})
        out = {"status": response.status_code, "body": response.json(), "starts": starts,
               "confirmed": monitor.confirmed}
        """
    )
    assert out["status"] == 200 and out["body"]["layer"] == "notes"
    assert out["confirmed"] == ["p1"]
    assert [s["layer"] for s in out["starts"]] == ["notes"]


def test_prompt_answer_assist_is_refused_without_instructor() -> None:
    out = _prompt_run(
        """
        response = client.post("/api/autostart/confirm", json={"prompt_id": "p1", "layer": "notes_plus_assist"})
        out = {"status": response.status_code, "detail": response.json()["detail"], "starts": starts,
               "confirmed": monitor.confirmed}
        """
    )
    assert out["status"] == 403 and out["detail"] == "layer_not_offered"
    assert out["starts"] == [] and out["confirmed"] == []


def test_decline_still_disarms_without_instructor() -> None:
    out = _prompt_run(
        """
        disarmed = []
        app.state.disarm = lambda *a, **k: disarmed.append(True)
        response = client.post("/api/autostart/decline", json={"prompt_id": "p1"})
        out = {"status": response.status_code, "disarmed": disarmed, "declined": monitor.declined}
        """
    )
    assert out["status"] == 200 and out["disarmed"] == [True] and out["declined"] == ["p1"]


def test_direct_live_coach_start_is_refused_without_instructor() -> None:
    out = _prompt_run(
        """
        response = client.post("/api/coach/on", json={"config": {}})
        out = {"status": response.status_code, "body": response.json()}
        """
    )
    assert out["status"] == 403
    assert out["body"]["detail"] == "Live coach is not installed"


def test_layer_policy_offers_only_notes_when_the_coach_is_not_installed() -> None:
    from oncue.server.layer_policy import ASSIST_LAYER, LIVE_COACH_NOT_INSTALLED, LayerPolicy, Refused

    class Allow:
        def allows(self, _feature: str) -> bool:
            return True

    policy = LayerPolicy(
        setup_complete=lambda: True,
        model_ready=lambda: True,
        feature_policy=Allow,
        enforce_ceiling=lambda _config: None,
        live_coach_installed=False,
    )
    assert policy.offered_layers() == ("notes",)
    refused = policy.check(session_id="s", source="manual", layer=ASSIST_LAYER, config={}, prompt=None)
    assert refused == Refused(LIVE_COACH_NOT_INSTALLED)


def test_consent_payload_offers_only_notes_without_instructor() -> None:
    out = _prompt_run(
        """
        from oncue.websocket import hub_core

        class Allow:
            def allows(self, _feature):
                return True

        hub_core.get_feature_policy = Allow  # a licensed install: only the missing extra can hold it back
        out = {
            "layers": hub_core.offered_layers(),
            "pending": hub_core._pending_with_layers(monitor)["offered_layers"],
        }
        """
    )
    assert out["layers"] == ["notes"] and out["pending"] == ["notes"]


def test_offered_layers_still_offer_assist_with_instructor_and_licence(monkeypatch: pytest.MonkeyPatch) -> None:
    from oncue.websocket import hub_core

    class Allow:
        def allows(self, _feature: str) -> bool:
            return True

    monkeypatch.setattr(hub_core, "get_feature_policy", Allow)
    monkeypatch.setattr(hub_core, "live_coach_installed", lambda: True)
    assert hub_core.offered_layers() == ["notes", "notes_plus_assist"]
    monkeypatch.setattr(hub_core, "live_coach_installed", lambda: False)
    assert hub_core.offered_layers() == ["notes"]
