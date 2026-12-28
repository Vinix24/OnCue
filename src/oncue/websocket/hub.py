"""FastAPI WebSocket pub/sub hub wrapper."""

from __future__ import annotations

import asyncio
import logging
import sys
from collections.abc import Awaitable, Callable, Sequence
from concurrent.futures import Future
from contextlib import asynccontextmanager
from dataclasses import replace
from threading import Thread
from typing import Any

from fastapi import APIRouter, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.responses import Response

from oncue.audio import mic_trigger, mic_usage
from oncue.core import browser_call_context, calendar_ics_fetch, calendar_ics_parse
from oncue.core.autostart_monitor import (
    STATE_ARMED,
    STATE_IDLE,
    TRIGGER_TELEPHONY,
    AutostartMonitorConfig,
    DetectFn,
    RuntimeAutostartMonitor,
    get_active_monitor,
    run_autostart_monitor_loop,
    set_active_monitor,
)
from oncue.core.config import env_bool, env_float
from oncue.core.measurement_signals import start_pro_license_heartbeat
from oncue.notetaker.settings_api import autostart_enabled
from oncue.websocket import hub_api, hub_core, hub_static, hub_upload, hub_wizard
from oncue.wizard.detectors import detect_prompt_consent

logger = logging.getLogger(__name__)

_heartbeat: Any = None
_autostart_monitor_task: asyncio.Task[None] | None = None
_autostart_stop_event: asyncio.Event | None = None
_autostart_lock = asyncio.Lock()
_call_ended_handler: Callable[[str, str], Awaitable[None]] | None = None
_prompt_event_handler: Callable[[dict], Awaitable[None]] | None = None  # the bar's copy of the prompt lifecycle

# Auto-armed calls have no user-supplied call config (no dashboard round-trip
# happened before the session started), so a fixed default preset is used. The
# "sales" preset is the same default the sample-aha replay uses.
_AUTOSTART_DEFAULT_PRESET = "sales"

# Prospect source for a telephony-triggered auto-arm: the process tap on the
# macOS telephony daemon, the only route that captures phone/FaceTime audio.
_TELEPHONY_PROSPECT_SOURCE = "audiotee_call"


def _build_autostart_call_config(trigger: str | None = None) -> dict[str, Any]:
    """Build the start-call config for a runtime auto-armed session.

    ``consent`` is marked ``asked=True, given=True`` here deliberately: reaching
    this point already required the user's explicit per-call confirm-consent
    tick (``RuntimeAutostartMonitor.confirm_consent()``), so this *is* the fresh
    consent signal for this call, not a silent bypass of it.

    ``trigger`` picks the prospect audio source. A telephony trigger sets
    ``prospect_source = "audiotee_call"`` (the phone-call tap); a video trigger
    (or unknown) sets nothing, so the configured ``PROSPECT_SOURCE`` applies
    exactly as before.
    """

    config: dict[str, Any] = {
        "preset_name": _AUTOSTART_DEFAULT_PRESET,
        "install_code": "",
        "consent": {"asked": True, "given": True},
    }
    if trigger == TRIGGER_TELEPHONY:
        config["prospect_source"] = _TELEPHONY_PROSPECT_SOURCE
    return config


def _call_or_recording_active() -> bool:
    """Pause new prompts during recordings; an armed monitor still watches for release."""
    rec = hub_core.get_state().recording
    if rec.starting:
        return True
    monitor = get_active_monitor()
    if monitor is not None and monitor.state == STATE_ARMED:
        return False
    return hub_core.call_active() or rec.engine is not None


def _make_autostart_monitor(
    *, one_server: bool = False, on_call_ended: Callable[[str, str], Awaitable[None]] | None = None
) -> RuntimeAutostartMonitor | None:
    """``one_server``: the notetaker runs in this process and arms the session itself."""
    if sys.platform == "darwin" and not mic_usage.mic_usage_available():
        logger.warning("Runtime auto-arm: autostart by microphone use is not available on this Mac.")
        return None
    prompted = False

    def _tell_bar(message: dict) -> None:
        if _prompt_event_handler is not None:
            asyncio.create_task(_prompt_event_handler(message))

    def _on_consent_required(prompt_id: str, process_name: str, source: str) -> None:
        nonlocal prompted
        prompted = True
        offered = hub_core.offered_layers()
        _tell_bar(
            {
                "type": "consent_required",
                "prompt_id": prompt_id,
                "app": process_name,
                "source": source,
                "offered_layers": offered,
            }
        )
        asyncio.create_task(
            hub_core.broadcast(
                "system",
                {
                    "type": "autostart_consent_required",
                    "prompt_id": prompt_id,
                    "process": process_name,
                    "source": source,
                    "offered_layers": offered,
                },
            )
        )

    def _on_consent_resolved(prompt_id: str, outcome: str) -> None:
        _tell_bar({"type": "consent_resolved", "prompt_id": prompt_id, "outcome": outcome})
        asyncio.create_task(
            hub_core.broadcast(
                "system",
                {"type": "consent_resolved", "prompt_id": prompt_id, "outcome": outcome},
            )
        )

    def _on_call_ended(prompt_id: str, trigger: str) -> None:
        if on_call_ended is not None:
            asyncio.create_task(on_call_ended(prompt_id, trigger))
        else:
            logger.info("Call ended (%s, %s): no recording handler.", prompt_id, trigger)

    def _on_session_arm(process_name: str) -> None:
        # Read the trigger now: it is only guaranteed set while confirm_consent()
        # is still on the stack, not when the scheduled task runs.
        trigger = monitor.active_trigger
        logger.info("Runtime auto-arm: session-arm triggered by '%s' (%s).", process_name, trigger)

        async def _arm() -> None:
            config = _build_autostart_call_config(trigger)
            missing = hub_core.missing_entitlements(config)
            if missing and "prospect_source" in config:
                # The only feature the per-trigger source adds is the phone-call
                # tap. Without it do not block the session: fall back to the
                # configured prospect source and re-check the plain config.
                logger.warning(
                    "Runtime auto-arm: phone call detected but the license lacks %s; "
                    "falling back to the configured prospect source.",
                    ", ".join(missing),
                )
                config = _build_autostart_call_config(None)
                missing = hub_core.missing_entitlements(config)
            if missing:
                # Detection only raises a consent prompt. Apply the start-call
                # entitlement check here, like every apply_start_call() caller.
                logger.warning("Runtime auto-arm blocked: missing entitlements %s", missing)
                return
            async with hub_core._config_lock:
                if hub_core.call_active():
                    # ADR-004 decision 4: a Yes is a normal start, and a normal
                    # start never replaces a call that is already running.
                    logger.info("Runtime auto-arm: a call is already active; nothing started.")
                    return
                hub_core.apply_start_call(config)
            await hub_core.broadcast("config", {"type": "start_call", "config": config})

        asyncio.create_task(_arm())

    monitor = RuntimeAutostartMonitor(
        config=AutostartMonitorConfig.from_env(),
        on_consent_required=_on_consent_required,
        on_consent_resolved=_on_consent_resolved,
        on_call_ended=_on_call_ended,
        on_session_arm=None if one_server else _on_session_arm,
    )
    if one_server:
        monitor.consent_arm_check = detect_prompt_consent  # the Mac app has no login agent to look for
    if sys.platform == "darwin":
        interval = env_float("AUTOSTART_POLL_INTERVAL_S", 2.0) or 2.0
        trigger = mic_trigger.MicTrigger(
            start_debounce_s=interval * monitor.config.debounce_arm_polls,
            release_debounce_s=interval * monitor.config.debounce_disarm_polls,
            browser_label=browser_call_context.name_for_browser,
        )
        monitor.config = replace(monitor.config, debounce_arm_polls=1, debounce_disarm_polls=1)

        def detect(detector: DetectFn, candidates: tuple[str, ...]) -> tuple[str | None, int | None, list[str]]:
            result = detector(candidates)  # Failed reads must still raise, even after an answer.
            return (None, None, []) if prompted and monitor.state == STATE_IDLE else result

        async def prepare_tick() -> None:
            nonlocal prompted
            result: Future[list[mic_trigger.MicTriggerEvent]] = Future()
            result.set_running_or_notify_cancel()

            def poll() -> None:
                try:
                    result.set_result(trigger.poll())
                except Exception as exc:
                    result.set_exception(exc)

            Thread(target=poll, daemon=True).start()  # Native I/O must not delay process exit.
            events = await asyncio.wrap_future(result)
            if any(event.kind == "ended" for event in events):
                prompted = False

        monitor.prepare_tick = prepare_tick
        monitor.detect_fn = lambda candidates: detect(trigger.detect_video, candidates)
        monitor.telephony_detect_fn = lambda candidates: detect(trigger.detect_telephony, candidates)
    return monitor


async def start_services(
    *,
    one_server: bool = False,
    on_call_ended: Callable[[str, str], Awaitable[None]] | None = None,
    on_prompt_event: Callable[[dict], Awaitable[None]] | None = None,
) -> None:
    """The license heartbeat and the autostart monitor; the lifespan of the hub app and of the one app share it."""
    global _heartbeat, _call_ended_handler, _prompt_event_handler
    _call_ended_handler = on_call_ended
    _prompt_event_handler = on_prompt_event
    _heartbeat = start_pro_license_heartbeat()
    await restart_autostart(one_server=one_server)
    calendar_ics_parse.register_handler()
    calendar_ics_fetch.start_loop()


async def restart_autostart(*, one_server: bool = True) -> None:
    """Apply the saved switch, serializing changes; saving On again keeps the current call identity."""
    global _autostart_monitor_task, _autostart_stop_event
    async with _autostart_lock:
        enabled = env_bool("AUTOSTART_MONITOR_ENABLED", True) and (not one_server or autostart_enabled())
        if enabled and _autostart_monitor_task is not None and not _autostart_monitor_task.done():
            return
        await _stop_autostart_monitor()
        if not enabled:
            return
        monitor = _make_autostart_monitor(one_server=one_server, on_call_ended=_call_ended_handler)
        if monitor is None:
            return
        _autostart_stop_event = asyncio.Event()
        set_active_monitor(monitor)
        _autostart_monitor_task = asyncio.create_task(
            run_autostart_monitor_loop(
                monitor,
                _autostart_stop_event,
                poll_interval_s=env_float("AUTOSTART_POLL_INTERVAL_S", 2.0) or 2.0,
                is_call_active=_call_or_recording_active,
            )
        )


async def _stop_autostart_monitor() -> None:
    """Called under the lifecycle lock; withdraw consent before waiting for the loop to exit."""
    global _autostart_monitor_task, _autostart_stop_event
    if (monitor := get_active_monitor()) is not None:
        monitor.withdraw_pending()
    set_active_monitor(None)
    if _autostart_stop_event is not None:
        _autostart_stop_event.set()
    if _autostart_monitor_task is not None:
        try:
            await asyncio.wait_for(_autostart_monitor_task, timeout=2.0)
        except TimeoutError:
            logger.warning("Runtime auto-arm: monitor cancelled after 2 seconds waiting to stop.")
    _autostart_monitor_task = None
    _autostart_stop_event = None


async def stop_services() -> None:
    await calendar_ics_fetch.stop_loop()
    if _heartbeat is not None:
        _heartbeat.stop()
    async with _autostart_lock:
        await _stop_autostart_monitor()


@asynccontextmanager
async def _lifespan(app: FastAPI):
    await start_services()
    yield
    await stop_services()


def _content_security_policy() -> str:
    # One server is one origin.
    return (
        "default-src 'self'; "
        "script-src 'self' 'unsafe-inline'; "
        "style-src 'self' 'unsafe-inline'; "
        "connect-src 'self' http://localhost:8760 http://127.0.0.1:8760 ws://localhost:8760 ws://127.0.0.1:8760"
        "; "
        "img-src 'self' data: https:; font-src 'self' data:; "
        "object-src 'none'; base-uri 'none'; frame-ancestors 'self'"
    )


def build_app(
    *,
    lifespan: Any = None,
    leading_routers: Sequence[APIRouter] = (),
    port: int = 8760,
    one_server: bool = False,
) -> FastAPI:
    """The hub app. ``leading_routers`` are included before the hub's, so their paths win a clash.

    ``one_server`` is the app that also serves the notetaker: only the Host header of this
    computer is accepted, and the CSP names one origin.
    """
    application = FastAPI(lifespan=lifespan)
    application.add_middleware(
        CORSMiddleware,
        allow_origins=[f"http://localhost:{port}", f"http://127.0.0.1:{port}"],
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=["Content-Type", "X-Sales-Copilot-Token"],
    )

    @application.middleware("http")
    async def security_headers(request: Request, call_next) -> Response:
        response = await call_next(request)
        response.headers["Content-Security-Policy"] = _content_security_policy()
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "SAMEORIGIN"
        # After an update the browser must ask for the new screens and texts instead of reusing the old ones.
        if not response.headers.get("content-type", "").startswith("audio/"):
            response.headers.setdefault("Cache-Control", "no-cache")
        return response

    if one_server:
        application.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])
    for leading in leading_routers:
        application.include_router(leading)
    application.include_router(hub_core.router)
    application.include_router(hub_api.router)
    application.include_router(hub_upload.router)
    application.include_router(hub_wizard.router)
    hub_static.mount_static_apps(application)
    return application


app = build_app(lifespan=_lifespan)

_subscribers = hub_core._subscribers

UPLOAD_ROOT = hub_upload.UPLOAD_ROOT
MAX_UPLOAD_BYTES = hub_upload.MAX_UPLOAD_BYTES
ALLOWED_EXTENSIONS = hub_upload.ALLOWED_EXTENSIONS

broadcast = hub_core.broadcast
get_latest_config = hub_core.get_latest_config
reset_config_state = hub_core.reset_config_state
wait_for_start_call = hub_core.wait_for_start_call
wait_for_end_call = hub_core.wait_for_end_call
close_all_connections = hub_core.close_all_connections


def run_hub(host: str, port: int) -> None:
    import uvicorn

    if host not in {"localhost", "127.0.0.1"}:
        raise ValueError("The local WebSocket hub must bind to localhost")
    uvicorn.run(app, host=host, port=port, log_level="info")
