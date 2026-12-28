"""The Live coach call loop on a running recording (plan een-server, sections 1.4 and 1.5).

``CallOrchestrator.run`` is ``oncue.__main__._run_call`` for the one server: the
layer session says when to stop (the layer is switched off), and talk-time and the
transcriber hear the recording through the subscriptions the session hands them instead
of opening their own capture. The old ``python -m oncue`` entry keeps its own loop.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from typing import Any

from oncue.__main__ import _guarded_task, _report_missing_module
from oncue.core.config import CallConfig, WebSocketConfig
from oncue.modules.talk_time.__main__ import main as talk_time_main
from oncue.modules.transcriber.__main__ import main as transcriber_main
from oncue.server.recording import ConsumerAudio

logger = logging.getLogger(__name__)


@dataclass
class LayerSession:
    """One attach of the layer: from switching it on to switching it off."""

    call_config: CallConfig
    module_configs: dict[str, Any]
    #: consumer ("transcriber", "talk_time") -> that consumer's own subscriptions.
    audio: dict[str, ConsumerAudio]
    session_id: str | None = None
    stop_event: asyncio.Event = field(default_factory=asyncio.Event)
    crashed: set[str] = field(default_factory=set)


def live_consumers(call_config: CallConfig) -> tuple[str, ...]:
    """The modules of this call that need the recording's audio."""
    consumers = []
    if call_config.enable_transcriber:
        consumers.append("transcriber")
    if call_config.enable_talk_time:
        consumers.append("talk_time")
    return tuple(consumers)


class CallOrchestrator:
    def __init__(self, ws_config: WebSocketConfig | None = None) -> None:
        self._ws_config = ws_config

    async def run(self, session: LayerSession) -> None:
        """Run the layer's modules until ``session.stop_event``, then cancel and await them."""
        ws_config = self._ws_config or WebSocketConfig.from_env()
        stop_event = session.stop_event
        configs = session.module_configs
        tasks: list[asyncio.Task[None]] = []

        def spawn(coro: Any, name: str) -> None:
            tasks.append(
                asyncio.create_task(_guarded_task(coro, name, session.crashed, ws_config), name=f"layer-{name}")
            )

        try:
            if "talk_time" in session.audio:
                spawn(
                    talk_time_main(
                        stop_event=stop_event,
                        register_signals=False,
                        talk_time_config=configs["talk_time"],
                        audio_streams=list(session.audio["talk_time"].streams),
                    ),
                    "talk_time",
                )
            if "transcriber" in session.audio:
                spawn(
                    transcriber_main(
                        stop_event=stop_event,
                        register_signals=False,
                        transcriber_config=configs["transcriber"],
                        audio_streams=list(session.audio["transcriber"].streams),
                    ),
                    "transcriber",
                )
            if session.call_config.enable_detector:
                try:
                    from oncue.modules.detector.__main__ import main as detector_main
                except ImportError as exc:
                    await _report_missing_module("detector", exc, session.crashed, ws_config)
                else:
                    spawn(
                        detector_main(
                            stop_event=stop_event,
                            register_signals=False,
                            detector_config=configs["detector"],
                            insight_config=configs["insight"],
                            slides_config=configs["slides"],
                            context_docs=session.call_config.context_docs,
                            session_id=session.session_id,
                            client_slug=session.call_config.client_slug,
                        ),
                        "detector",
                    )
            await stop_event.wait()
        finally:
            for task in tasks:
                task.cancel()
            for task in tasks:
                try:
                    await task
                except asyncio.CancelledError:
                    pass
                except Exception as exc:
                    logger.exception("Layer task '%s' exited with error: %s", task.get_name(), exc)
