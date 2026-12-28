"""Attach and detach the Live coach layer on a running recording (plan een-server, 1.4-1.5).

The engine is never touched by the layer: attaching only adds subscriptions and the layer
task, detaching only removes them. Each consumer gets its own ``ConsumerAudio`` and is
closed on its own. While the layer is on, the recording's 120 s silence auto-stop is off for the rest of that
recording (plan 1.9): detaching does not re-arm it; the next recording starts fresh.
``enable`` is the way in: it runs the ``LayerPolicy`` checks under the same lock as the attach.
The report lives from the first attach in a recording to ``finish_session``, one span per attach (1.7).
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from oncue.__main__ import _parse_call_config
from oncue.core.config import CallConfig, build_module_configs, env_int
from oncue.core.recording_library import read_metadata
from oncue.modules.reports.enrichment import wait_for_pending_reports
from oncue.server.layer_policy import ASSIST_LAYER, LayerPolicy, Ok, PromptState, Refused, Source
from oncue.server.orchestrator import CallOrchestrator, LayerSession, live_consumers
from oncue.server.recording import ConsumerAudio, NoLiveRecordingError, RecordingController, StartResult
from oncue.server.state import AppState
from oncue.websocket import hub_core
from oncue.websocket.hub_core import _apply_klant_config, _resolve_llm_provider

logger = logging.getLogger(__name__)


async def _publish_coaching(payload: dict[str, Any]) -> None:
    await hub_core.broadcast("coaching", payload)


# After a timeout, how long a cancelled report task gets to release the hub before the lock is let go.
TRACKER_STOP_GRACE_S = 5.0

RunReport = Callable[[LayerSession, asyncio.Event, Path, list[dict[str, int | None]], asyncio.Event], Awaitable[None]]


async def _run_report(session: LayerSession, stop: asyncio.Event, session_dir: Path, spans: list, ended) -> None:
    try:
        from oncue.modules.reports.__main__ import main as reports_main
    except ImportError as exc:
        logger.warning("Live coach report not started: %s", exc)
        return
    cfg = session.call_config
    await reports_main(
        stop_event=stop,
        register_signals=False,
        prospect_name=cfg.prospect_name,
        prospect_company=cfg.prospect_company,
        context_docs=cfg.context_docs,
        session_id=session.session_id,
        client_slug=cfg.client_slug,
        aflevering=cfg.aflevering,
        detector_config=session.module_configs["detector"],
        ui_labels=cfg.ui_labels,
        audio_dir=session_dir,
        spans=spans,
        tracker_ended=ended,
    )


@dataclass
class _Report:
    session_dir: Path
    stop: asyncio.Event
    spans: list[dict[str, int | None]]
    task: asyncio.Task[None]
    ended: asyncio.Event  # set once its tracker takes no more hub events


async def _await_report(task: asyncio.Task[None]) -> None:
    await task
    await wait_for_pending_reports()


@dataclass(frozen=True)
class AttachResult:
    """``reason`` is ``already_on``, ``no_recording`` or ``no_audio`` when ``ok`` is false."""

    ok: bool
    reason: str | None = None
    #: label -> why that side gives no audio; each one was sent as an ``audio_warning``.
    missing: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class PromptStart:
    """``layer`` is what runs (None: nothing started); ``reason`` says why."""

    layer: str | None = None
    reason: str | None = None


class CoachController:
    def __init__(
        self,
        state: AppState,
        recording: RecordingController,
        run_layer: Callable[[LayerSession], Awaitable[None]] | None = None,
        publish_coaching: Callable[[dict[str, Any]], Awaitable[None]] = _publish_coaching,
        policy: LayerPolicy | None = None,
        audit: Callable[[dict[str, Any]], None] | None = None,
        run_report: RunReport = _run_report,
    ) -> None:
        self._policy = policy
        self._audit = audit
        self._state = state
        self._recording = recording
        self._run_layer = run_layer or CallOrchestrator().run
        self._publish_coaching = publish_coaching
        self._lock = asyncio.Lock()
        self.start_call_lock = asyncio.Lock()
        #: the config the layer that is on was enabled with
        self.config: dict[str, Any] | None = None
        self._session: LayerSession | None = None
        self._task: asyncio.Task[None] | None = None
        self._engine: Any = None
        self._run_report = run_report
        #: session_dir -> its report; a stopped recording's report never takes the next one's spans.
        self._reports: dict[Path, _Report] = {}
        self._span: dict[str, int | None] | None = None
        self._late: set[asyncio.Task[None]] = set()  # reports still running after the stop's bound

    @property
    def session_id(self) -> str | None:
        """The id of the layer that is on now, or ``None``."""
        return self._session.session_id if self._session is not None else None

    @property
    def attached(self) -> bool:
        return self._session is not None

    async def enable(
        self,
        call_config: CallConfig,
        module_configs: dict[str, Any],
        *,
        session_id: str,
        source: Source,
        layer: str,
        config: dict[str, Any],
        prompt: PromptState | None = None,
        engine: Any = None,
        attach_audio: bool = True,
        checked: Ok | None = None,
    ) -> AttachResult | Refused:
        """Check, then attach, under one lock. A refusal leaves nothing behind but one audit line.

        ``attach_audio=False`` is the demo (sample-aha): the detector runs on the replayed transcript,
        with no recording, no subscriptions and no report (there is no session folder to write it to).
        ``checked``: a ``LayerPolicy`` result the caller already has (a prompt start).
        """
        if self._policy is None or self._audit is None:
            raise RuntimeError("the Live coach cannot be enabled without a policy and an audit writer")
        async with self._lock:
            if self._session is not None:
                return self._refuse(session_id, layer, Refused("already_on"))
            if checked is None:
                checked = self._policy.check(
                    session_id=session_id, source=source, layer=layer, config=config, prompt=prompt
                )
            if isinstance(checked, Refused):
                return self._refuse(session_id, layer, checked)
            # ADR-005: the decision is recorded before the transition. No record, no attach.
            self._write_audit(self._on_record(session_id, layer, config, checked))
            try:
                if attach_audio:
                    attached = await self.attach(
                        call_config, module_configs, session_id=session_id, lock_held=True, expect_engine=engine
                    )
                else:
                    attached = self._attach_without_audio(call_config, module_configs, session_id)
            except BaseException:
                self._record_failed(session_id, "attach_error")
                raise
            if not attached.ok:
                reason = attached.reason or "attach_failed"
                self._record_failed(session_id, reason)
                return Refused(reason)
            self._state.coach.call_active = True
            self._state.coach.session = session_id
            self.config = config
            return attached

    async def arm(
        self, config: dict[str, Any], *, session_id: str = "armed", layer: str = ASSIST_LAYER, replace: bool = False
    ) -> Ok | Refused:
        """Row 1: Live coach on with no recording. Runs the checks, stores the config; nothing starts.
        A refusal leaves the state as it was. ``replace`` lets a newer config take over an arm."""
        if self._policy is None or self._audit is None:
            raise RuntimeError("the Live coach cannot be armed without a policy and an audit writer")
        async with self._lock:
            with self._state.lock:
                if self._session is not None or (self._state.coach.armed and not replace):
                    return self._refuse(session_id, layer, Refused("already_on"))
            checked = self._policy.check(
                session_id=session_id, source="manual", layer=layer, config=config, prompt=None
            )
            if isinstance(checked, Refused):
                return self._refuse(session_id, layer, checked)
            with self._state.lock:
                rec = self._state.recording
                if rec.engine is not None or rec.starting:
                    return self._refuse(session_id, layer, Refused("recording_started"))
                self._state.coach.armed, self._state.coach.armed_config = True, config
                self._state.coach.arm_reason = None
            return checked

    def disarm(self, reason: str | None = None) -> bool:
        """Rows 9 and the prompt rule: clear the arm; ``reason`` is shown in the state. True if it was armed."""
        with self._state.lock:
            was = self._state.coach.armed
            self._state.coach.armed, self._state.coach.armed_config = False, None
            if was:
                self._state.coach.arm_reason = reason
            return was

    async def attach_armed(self, started: StartResult) -> None:
        """Rows 3 and 10, called after every recording start. The arm is consumed either way: a failed
        start clears it with the reason; a failed attach check leaves a notes-only recording and the reason."""
        with self._state.lock:
            config = self._state.coach.armed_config if self._state.coach.armed else None
            engine = self._state.recording.engine
        if config is None:
            return
        if started.status == "busy":
            return  # a second start while the first is still starting: the arm waits for the real one
        if not started.ok or engine is None:
            self.disarm(started.reason or started.status)
            return
        self.disarm()
        try:
            config = dict(config)  # a copy: klant.yaml is applied again, the stored arm stays as it was
            _apply_klant_config(config)  # a profile tightened since the arm must still cap the provider
            call_config = _parse_call_config(config)
            result = await self.enable(
                call_config,
                build_module_configs(call_config),
                session_id=Path(engine.snapshot().directory).name,
                source="manual",
                layer=ASSIST_LAYER,
                config=config,
                engine=engine,
            )
        except ValueError as exc:
            result = Refused(str(exc))
        if isinstance(result, Refused):
            with self._state.lock:
                self._state.coach.arm_reason = result.reason
            return
        await self.publish_started(config)

    async def publish_started(self, config: dict[str, Any]) -> None:
        """The config of an attached call, for the hub's late subscribers and the open dashboard."""
        async with hub_core._config_lock:
            hub_core.apply_start_call(config)
        await hub_core.broadcast("config", {"type": "start_call", "config": config})

    def check(self, session_id: str, config: dict[str, Any]) -> Ok | Refused:
        """Every layer check for a Start Call, without enabling; a refusal writes its audit line."""
        if self._policy is None:
            raise RuntimeError("the Live coach cannot be checked without a policy")
        checked = self._policy.check(
            session_id=session_id, source="start_call", layer=ASSIST_LAYER, config=config, prompt=None
        )
        return self._refuse(session_id, ASSIST_LAYER, checked) if isinstance(checked, Refused) else checked

    async def start_from_prompt(
        self,
        monitor: Any,
        prompt_id: str,
        layer: str,
        *,
        build_config: Callable[[str], dict[str, Any]],
        start_refusal: Callable[[], str | None],
        start: Callable[[tuple[bool, bool], dict[str, Any]], Awaitable[Any]],
    ) -> PromptStart:
        """The Yes of a prompt. ``notes_plus_assist`` runs every layer check before anything starts (a
        refusal starts nothing and expires the prompt), then attaches without a second check. An
        unoffered layer leaves the prompt open."""
        if self._policy is None or self._audit is None:
            raise RuntimeError("the Live coach cannot start from a prompt without a policy and an audit writer")
        pending = monitor.pending_prompt()
        if pending is None or pending["prompt_id"] != prompt_id:
            return PromptStart(reason="no_pending_prompt")
        self.disarm()  # a prompt answer outranks the arm (plan 1.5)
        offered = self._policy.offered_layers()
        if layer not in offered:
            logger.info("Autostart prompt answered with a layer that was not offered: %s", layer)
            self._write_audit(
                {
                    "event_type": "consent",
                    "consent_asked": True,
                    "consent_given": False,
                    "prompt_id": prompt_id,
                    "offered_layers": list(offered),
                    "rejected_layer": layer,
                }
            )
            return PromptStart(reason="layer_not_offered")
        config = build_config(pending["source"])
        checked: Ok | None = None
        call_config: CallConfig | None = None
        if layer == ASSIST_LAYER:
            try:
                _apply_klant_config(config)
                call_config = _parse_call_config(config)
            except ValueError as exc:
                logger.warning("Autostart assistant not started: %s", exc)
                monitor.withdraw_pending()
                return PromptStart(reason="config_invalid")
            result = self._policy.check(
                session_id=prompt_id,
                source="prompt",
                layer=layer,
                config=config,
                prompt=PromptState(offered, monitor.withdraw_pending),
            )
            if isinstance(result, Refused):
                monitor.withdraw_pending()  # idempotent; a lapse already expired it
                self._refuse(prompt_id, layer, result)
                return PromptStart(reason=result.reason)
            checked = result
        reason = start_refusal()
        if reason is not None:
            monitor.withdraw_pending()
            self._refuse(prompt_id, layer, Refused(reason))
            return PromptStart(reason=reason)
        if not monitor.confirm_consent(prompt_id):
            return PromptStart(reason="no_pending_prompt")
        fields = {"prompt_id": prompt_id, "layer": layer, "offered_layers": offered}
        if "prospect_source" in config:
            fields["prospect_source"] = config["prospect_source"]
        started = await start((True, True), fields)
        if not started.ok:
            reason = started.reason or started.status
            monitor.notify_call_ended()
            self._refuse(prompt_id, layer, Refused(reason))
            if monitor.on_consent_resolved is not None:
                monitor.on_consent_resolved(prompt_id, "expired")
            return PromptStart(reason=reason)
        if call_config is None:
            return PromptStart(layer=layer)
        with self._state.lock:
            engine = self._state.recording.engine
        if engine is None:
            return PromptStart(layer="notes", reason="no_recording")
        result = await self.enable(
            call_config,
            build_module_configs(call_config),
            session_id=Path(engine.snapshot().directory).name,
            source="prompt",
            layer=layer,
            config=config,
            engine=engine,
            checked=checked,
        )
        if isinstance(result, Refused):
            return PromptStart(layer="notes", reason=result.reason)
        return PromptStart(layer=layer)

    def _refuse(self, session_id: str, layer: str, refused: Refused) -> Refused:
        record = {"event_type": "coach_layer_refused", "session_id": session_id, "reason": refused.reason}
        if refused.reason == "layer_not_offered":
            record["rejected_layer"] = layer
        logger.info("Live coach not enabled: %s", refused.reason)
        try:
            self._write_audit(record)
        except Exception:  # vnx-silent-except: the refusal stands; the lost audit line is logged
            logger.exception("Could not write coach_layer_refused for session %s", session_id)
        return refused

    def _record_failed(self, session_id: str, reason: str) -> None:
        try:
            self._write_audit({"event_type": "coach_layer_failed", "session_id": session_id, "reason": reason})
        except Exception:  # vnx-silent-except: the failure stands; the lost audit line is logged
            logger.exception("Could not write coach_layer_failed for session %s", session_id)

    def _write_audit(self, record: dict[str, Any]) -> None:
        assert self._audit is not None
        self._audit({"ts": datetime.now(UTC).isoformat(), **record})

    @staticmethod
    def _on_record(session_id: str, layer: str, config: dict[str, Any], checked: Ok) -> dict[str, Any]:
        return {
            "event_type": "coach_layer_on",
            "session_id": session_id,
            "layer": layer,
            "privacy_profile": config.get("privacy"),
            "provider": _resolve_llm_provider(config),
            "features": list(checked.features),
        }

    async def attach(
        self,
        call_config: CallConfig,
        module_configs: dict[str, Any],
        *,
        session_id: str | None = None,
        lock_held: bool = False,
        expect_engine: Any = None,
    ) -> AttachResult:
        async with contextlib.nullcontext() if lock_held else self._lock:
            if self._session is not None:
                return AttachResult(False, "already_on")
            audio: dict[str, ConsumerAudio] = {}
            try:
                for consumer in live_consumers(call_config):
                    audio[consumer] = self._recording.attach_live(consumer)
            except NoLiveRecordingError as exc:
                _close_all(audio)
                logger.info("Live coach not attached: %s", exc)
                return AttachResult(False, "no_recording")
            if any(not consumer_audio.streams for consumer_audio in audio.values()):
                _close_all(audio)
                logger.warning("Live coach not attached: the recording has no audio stream to hear")
                return AttachResult(False, "no_audio")
            with self._state.lock:
                engine = self._state.recording.engine
            if engine is None or (expect_engine is not None and engine is not expect_engine):
                # the recording stopped, or was replaced, between the request and here
                _close_all(audio)
                return AttachResult(False, "no_recording")
            auto_stop_before = engine.auto_stop_enabled
            engine.set_auto_stop_enabled(False)
            # Every consumer hears the same recording, so the first one names the gaps.
            missing = dict(next(iter(audio.values())).missing) if audio else {}
            try:
                for label, reason in missing.items():
                    logger.warning("Live coach attached without the %s stream: %s", label, reason)
                    await self._publish_coaching({"type": "audio_warning", "stream": label, "message": reason})
            except BaseException:
                # The layer never came on: give the recording back its auto-stop and its bus.
                _close_all(audio)
                engine.set_auto_stop_enabled(auto_stop_before)
                raise
            self._engine = engine
            with self._state.lock:
                self._state.recording.coached = True  # Q5: this recording may ask the silence question
            directory = engine.snapshot().directory
            self._session = LayerSession(
                call_config=call_config,
                module_configs=module_configs,
                audio=audio,
                session_id=session_id if session_id is not None or not directory else Path(directory).name,
            )
            self._task = asyncio.create_task(self._run_layer(self._session), name="live-coach-layer")
            self._open_span(self._session, engine)
            return AttachResult(True, missing=missing)

    def _attach_without_audio(
        self, call_config: CallConfig, module_configs: dict[str, Any], session_id: str
    ) -> AttachResult:
        self._session = LayerSession(
            call_config=call_config, module_configs=module_configs, audio={}, session_id=session_id
        )
        self._task = asyncio.create_task(self._run_layer(self._session), name="live-coach-layer")
        return AttachResult(True)

    def _open_span(self, session: LayerSession, engine: Any) -> None:
        """The first attach in a recording starts its report; every attach adds a span."""
        snap = engine.snapshot()
        directory = Path(snap.directory) if snap.directory else None
        report = self._reports.get(directory) if directory is not None else None
        if report is None and session.call_config.enable_reports and directory is not None:
            stop, spans, ended = asyncio.Event(), [], asyncio.Event()
            task = asyncio.create_task(self._run_report(session, stop, directory, spans, ended), name="coach-report")
            report = self._reports[directory] = _Report(directory, stop, spans, task, ended)
        if report is not None:
            self._span = {"from_ms": int(snap.elapsed_s * 1000), "to_ms": None}
            report.spans.append(self._span)

    def _close_span(self, to_ms: int | None) -> None:
        if self._span is not None:
            self._span["to_ms"], self._span = to_ms, None

    async def finish_session(self, session_dir: Path) -> asyncio.Future[None] | None:
        """Step 4 of the finalisation: layer off, report ended and awaited, bounded by REPORT_LLM_TIMEOUT_MS.

        A timeout or a failure is logged; transcription was queued before this ran and is never touched.
        """
        async with self._lock:  # only this recording's layer and report; a next recording keeps its own
            if self._session is not None and self._session.session_id == session_dir.name:
                await self.detach(off_reason="recording_stopped", lock_held=True)
            report = self._reports.pop(session_dir, None)
            if report is None:
                return None
            if report.spans and report.spans[-1]["to_ms"] is None:
                try:  # the layer stayed on until the stop: the span ends with the recording
                    report.spans[-1]["to_ms"] = int((read_metadata(session_dir) or {})["duration_ms"])
                except (KeyError, TypeError, ValueError):
                    logger.warning("No duration in %s; the last span stays open", session_dir.name)
            report.stop.set()
            # Lazy: llm_routing reaches instructor; only a session with the assistant layer gets here.
            from oncue.core.llm_routing import TASK_DEFAULT_TIMEOUT_MS

            timeout_s = (env_int("REPORT_LLM_TIMEOUT_MS") or TASK_DEFAULT_TIMEOUT_MS["report"] or 300_000) / 1000
            # Still under the lock: a next recording's layer publishes only once this tracker is off the hub.
            ended = asyncio.ensure_future(report.ended.wait())
            await asyncio.wait({ended, report.task}, timeout=timeout_s, return_when=asyncio.FIRST_COMPLETED)
            ended.cancel()
            if not report.ended.is_set() and not report.task.done():
                # The tracker still takes hub events: stop it before a next layer can attach.
                logger.error(
                    "The tracker of %s did not stop within %.0f s; its report is cancelled", session_dir.name, timeout_s
                )
                report.task.cancel()
                await asyncio.wait({report.task}, timeout=TRACKER_STOP_GRACE_S)
                if report.task.cancelled():
                    return None  # nothing left to await or to write late
        waiter = asyncio.ensure_future(_await_report(report.task))
        self._late.add(waiter)
        waiter.add_done_callback(functools.partial(self._report_done, session_dir.name))
        try:  # shielded: the stop is bounded, the report may still finish and write its file
            await asyncio.wait_for(asyncio.shield(waiter), timeout_s)
        except TimeoutError:
            logger.error("The Live coach report of %s did not finish within %.0f s", session_dir.name, timeout_s)
            return waiter  # still reading the audio: the caller cleans up when this is done
        except Exception:  # vnx-silent-except: logged once by _report_done, also after a timeout
            pass
        return None

    def _report_done(self, name: str, task: asyncio.Task[None]) -> None:
        self._late.discard(task)
        if not task.cancelled() and task.exception() is not None:
            logger.error("The Live coach report of %s failed", name, exc_info=task.exception())

    async def detach(self, *, off_reason: str, lock_held: bool = False) -> bool:
        """Switch the layer off; the recording and its report keep running. False when it was not on.

        One ``coach_layer_off`` line with ``off_reason`` names the layer's own session, written first
        under the coach lock. A failing audit write is logged and never keeps the layer on.
        """
        async with contextlib.nullcontext() if lock_held else self._lock:
            session, task = self._session, self._task
            if session is None or task is None:
                return False
            if self._audit is not None:
                try:
                    self._write_audit(
                        {"event_type": "coach_layer_off", "session_id": session.session_id, "reason": off_reason}
                    )
                except Exception:  # vnx-silent-except: switching off must not depend on the audit write
                    logger.exception("Could not write coach_layer_off for session %s", session.session_id)
            snap = self._engine.snapshot() if self._engine is not None else None
            self._close_span(int(snap.elapsed_s * 1000) if snap is not None and snap.recording else None)
            session.stop_event.set()
            try:
                await task
            except Exception:
                logger.exception("Live coach layer ended with an error")
            finally:
                _close_all(session.audio)
                self._session = None
                self._task = None
                self._engine = None
                self._state.coach.call_active = False
                self._state.coach.session = None
            return True


def _close_all(audio: dict[str, ConsumerAudio]) -> None:
    for consumer_audio in audio.values():
        consumer_audio.close()
