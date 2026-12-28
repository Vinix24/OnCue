"""The one FastAPI app: the notetaker's routes and the Live coach's, behind one lifespan."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, FastAPI

from oncue import __version__
from oncue.auth.feature_policy import get_feature_policy
from oncue.core import first_start
from oncue.core.audit_ledger import get_audit_writer
from oncue.core.context_docs import parse_client_slug_from_payload
from oncue.core.model_download import ModelDownloader
from oncue.core.paths import resolve_app_path, resolve_app_resource
from oncue.notetaker import api as nt_api
from oncue.notetaker.first_start_api import build_first_start_router
from oncue.server.coach import CoachController
from oncue.server.coach_routes import build_coach_router
from oncue.server.first_start_deps import build_first_start_deps
from oncue.server.layer_policy import LayerPolicy
from oncue.server.lifecycle import BarSupervisor, ServerRuntime
from oncue.server.state import coach_status, get_state
from oncue.websocket import hub, hub_api
from oncue.websocket.hub_core import (
    _enforce_task_ceiling,
    _enforce_transcription_ceiling,
    live_coach_installed,
)

# Live coach analysis needs the detector extra (``instructor``). The default Windows install has none:
# the controller still runs (it starts the notes layer) but the assistant layer is not offered.
LIVE_COACH_INSTALLED = live_coach_installed()


def _overrides(port: int) -> APIRouter:
    """Paths both route sets define; these win because they are included first."""
    router = APIRouter()

    @router.get("/api/config")
    async def config() -> dict[str, Any]:
        # The union: the hub's keys (one language source), this app's port, no route switch, coach status.
        return {
            **await hub_api.get_config(),
            "ws_port": port,
            "version": __version__,  # the Settings window's About and What's new tabs read it
            "can_switch_route": False,
            "coach": coach_status(get_state()),
        }

    return router


def _enforce_ceilings(config: dict[str, Any]) -> None:
    """Both start-call ceilings: the tasks' LLM providers and the transcription backend."""
    privacy, client_slug = config.get("privacy"), parse_client_slug_from_payload(config)
    _enforce_task_ceiling(config, privacy=privacy, client_slug=client_slug)
    _enforce_transcription_ceiling(config, privacy=privacy, client_slug=client_slug)


def create_app(*, port: int = 8760, bar: BarSupervisor | None = None, model_downloader: Any = None) -> FastAPI:
    """``bar`` is started and stopped by the lifespan; ``model_downloader`` feeds the page's download progress."""
    runtime = ServerRuntime(
        get_state(), resolve_app_path("data/sessions").resolve(), str(resolve_app_resource("bin/audiotee")), bar
    )
    runtime.model_downloader = model_downloader  # the start gate reads the same downloader as /model
    notetaker = nt_api.build_router(
        nt_api.NotetakerState(
            dashboard_dir=resolve_app_resource("dashboard"),
            sessions_dir=lambda: runtime.sessions_dir,
            port=lambda: port,
            state_message=runtime.state_message,
            model_downloader=lambda: model_downloader,
            can_reveal=lambda: runtime.state_message()["can_reveal"],
            feature_policy=get_feature_policy,
            app_state=runtime.state,
            controller=runtime.controller,
            handle_start=runtime.handle_start,
            handle_consent=runtime.handle_consent,
            restart_autostart=hub.restart_autostart,
            enqueue_transcription=runtime.transcription.enqueue,
        )
    )
    policy = LayerPolicy(
        setup_complete=lambda: first_start.is_complete(first_start.read_state(first_start.default_path())),
        model_ready=lambda: ModelDownloader().status()["state"] == "ready",
        feature_policy=get_feature_policy,
        enforce_ceiling=_enforce_ceilings,
        live_coach_installed=LIVE_COACH_INSTALLED,
    )
    wizard = build_first_start_router(
        build_first_start_deps(port=port, model_downloader=model_downloader, broadcast=runtime.controller.broadcast)
    )
    routers = [_overrides(port), notetaker, wizard]
    coach = CoachController(runtime.state, runtime.controller, policy=policy, audit=get_audit_writer().write)
    runtime.controller.finish_session = coach.finish_session
    runtime.after_start = coach.attach_armed
    routers.append(build_coach_router(coach, runtime.state, lambda: port))
    if not LIVE_COACH_INSTALLED:
        runtime.state.coach_available = False  # /api/config, /status and /ws report it
    # The notetaker's /ws is registered before the hub's /ws/{channel}.
    application = hub.build_app(
        lifespan=runtime.lifespan,
        leading_routers=routers,
        port=port,
        one_server=True,
    )
    application.state.runtime = runtime
    application.state.coach = coach  # the demo (sample-aha) reaches the Live coach through the app
    application.state.disarm = coach.disarm  # a prompt answer No clears the arm
    application.state.start_from_prompt = lambda monitor, prompt_id, layer: coach.start_from_prompt(
        monitor,
        prompt_id,
        layer,
        build_config=hub._build_autostart_call_config,
        start_refusal=runtime.start_refusal,
        start=runtime.start_for_prompt,
    )
    runtime.prompt_yes = lambda prompt_id, layer: hub_api.answer_prompt_yes(
        application.state.start_from_prompt, prompt_id, layer
    )
    runtime.prompt_no = lambda prompt_id: hub_api.answer_prompt_no(coach.disarm, prompt_id)
    return application
