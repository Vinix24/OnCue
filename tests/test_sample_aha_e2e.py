"""End-to-end test for the sample-aha replay path.

Verifies that a first-time user can click "Toon me wat het doet" and see a
curated Dutch sales call flow through the hub → detector without a microphone,
Whisper model or cloud LLM key.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from pathlib import Path

import pytest
import requests

from oncue.core.config import DetectorConfig, SlidesConfig
from oncue.modules.detector.__main__ import main as detector_main
from oncue.websocket import hub, hub_core
from oncue.websocket.hub_auth import get_hub_token
from tests.conftest_replay import WebSocketEventCollector

# (call language, sample file, expected pain point category, expected objection category).
# An English call loads config/presets/sales_en.yaml, whose objection routes come from
# config/objections_en.yaml, so its price objection is `price`, not the Dutch `prijs`.
SAMPLES = [
    pytest.param("nl", Path("data/samples/sample-aha.json"), "offerteproces", "prijs", id="nl"),
    pytest.param("en", Path("data/samples/sample-aha_en.json"), "quote_process", "price", id="en"),
]


@pytest.mark.asyncio
@pytest.mark.parametrize(("call_language", "sample_path", "pain_category", "objection_category"), SAMPLES)
async def test_sample_aha_pipeline_produces_pain_point_and_objection(
    call_language: str,
    sample_path: Path,
    pain_category: str,
    objection_category: str,
    running_hub: int,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Sample replay emits transcript, pain point, objection and suggestion events
    within the time budget, without audio hardware or a cloud LLM key."""
    host = "127.0.0.1"
    port = running_hub

    monkeypatch.setenv("WS_HUB_HOST", host)
    monkeypatch.setenv("WS_HUB_PORT", str(port))
    monkeypatch.setenv("LLM_PROVIDER", "none")
    monkeypatch.setenv("SHUTDOWN_TOKEN", "test-sample-aha")
    monkeypatch.setenv("ONCUE_LICENSE", "")

    assert sample_path.exists(), f"Curated sample missing: {sample_path}"
    monkeypatch.setenv("CALL_LANGUAGE", call_language)
    monkeypatch.setenv("CALL_LANGUAGE_SOURCE", "user")
    monkeypatch.delenv("SAMPLE_AHA_PATH", raising=False)

    token = get_hub_token()
    auth_headers = {"X-Sales-Copilot-Token": token}

    # Disable LLM-dependent features so the sample path works without an API key.
    detector_config = DetectorConfig(
        llm_provider="none",
        enable_suggestions=False,
        enable_summary=False,
        auto_phase_detection=False,
        call_language=call_language,
    )
    # Write the case DB into tmp_path — never the repo tree — so the run leaves
    # data/ pristine (only the curated sample ships in the OSS export).
    slides_config = SlidesConfig(case_db_sqlite_path=str(tmp_path / "cases_sample_aha.db"))

    collector_stop = asyncio.Event()
    collector = WebSocketEventCollector()
    await collector.start_all(host, port, collector_stop)

    detector_stop = asyncio.Event()
    detector_task = asyncio.create_task(
        detector_main(
            stop_event=detector_stop,
            register_signals=False,
            detector_config=detector_config,
            slides_config=slides_config,
            session_id="sample-aha-test",
        )
    )

    # Wait for the detector to subscribe to the transcript channel.
    deadline = time.monotonic() + 60.0
    while time.monotonic() < deadline:
        if len(hub._subscribers.get("transcript", set())) > 1:
            break
        await asyncio.sleep(0.05)
    assert len(hub._subscribers.get("transcript", set())) > 1, "Detector did not subscribe to /ws/transcript"

    start_s = time.monotonic()
    response = await asyncio.to_thread(
        requests.post,
        f"http://{host}:{port}/api/sample-aha/start",
        headers=auth_headers,
        json={"speed": 3.0},
        timeout=60,
    )
    assert response.status_code == 200, f"sample-aha/start failed: {response.status_code} {response.text}"

    async def _wait_for_hub_state(expected: str, timeout_s: float) -> bool:
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            if hub_core.status_state() == expected:
                return True
            await asyncio.sleep(0.05)
        return False

    # The player ends the call automatically when the sample finishes.
    assert await _wait_for_hub_state("waiting_for_config", 120.0), (
        "Hub did not return to waiting_for_config after sample"
    )
    elapsed_s = time.monotonic() - start_s

    # The detector may still be loading its model: wait for its events, then let the asserts name what is missing.
    with contextlib.suppress(TimeoutError):
        async with asyncio.timeout(60):
            while not (
                all((collector.pain_points, collector.objections, collector.suggestions, collector.talk_time_snapshots))
                and any(m.get("type") == "coaching_alert" for m in collector.coaching)
            ):
                await asyncio.sleep(0.05)

    collector_stop.set()
    detector_stop.set()
    await detector_task
    await collector.stop_all()

    assert elapsed_s < 120.0, f"Sample-aha replay exceeded 120 s budget: {elapsed_s:.1f}s"

    report = collector.report()
    assert report["transcripts"] >= 1, f"Expected transcripts, got: {report}"
    assert report["pain_points"] >= 1, f"Expected pain_points, got: {report}"
    assert report["objections"] >= 1, f"Expected objections, got: {report}"
    assert report["suggestions"] >= 1, f"Expected suggestions, got: {report}"
    # The player drives the real talk-time tracker with the sample's own time, so
    # the dashboard gets snapshots and the `coaching` channel gets an alert.
    assert len(collector.talk_time_snapshots) >= 1, f"Expected talk-time snapshots, got: {report}"
    assert {s["status"] for s in collector.talk_time_snapshots} != {"green"}, (
        f"Talk-time status never left green: {collector.talk_time_snapshots}"
    )
    coaching_alerts = [m for m in collector.coaching if m.get("type") == "coaching_alert"]
    assert coaching_alerts, f"Expected a coaching_alert on the coaching channel, got: {report}"
    last_snapshot = collector.talk_time_snapshots[-1]
    assert 0.0 < last_snapshot["cumulative_self_pct"] < 1.0
    assert last_snapshot["cumulative_prospect_pct"] > 0.0

    pain_categories = {p.get("category") for p in collector.pain_points}
    objection_categories = {o.get("category") for o in collector.objections}
    assert pain_category in pain_categories, f"Expected {pain_category} pain point, got: {collector.pain_points}"
    assert objection_category in objection_categories, (
        f"Expected {objection_category} objection, got: {collector.objections}"
    )
