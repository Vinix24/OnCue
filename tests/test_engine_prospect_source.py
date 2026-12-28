"""The recording engine picks the prospect source, including a phone call (plan 1.8)."""

from __future__ import annotations

import asyncio
import sys

import pytest

from oncue.audio import recorder_engine as engine_mod
from oncue.audio.calltap import CallTapStream
from oncue.audio.capture import AudioConfig, AudioTeeStream, DualAudioCapture, MicStream
from oncue.audio.recorder_engine import RecorderEngine
from oncue.auth.license_format import FEATURE_CALLTAP
from oncue.server.recording import RecordingController
from oncue.server.state import AppState


class _Policy:
    def __init__(self, allowed: set[str] | None = None) -> None:
        self._allowed = allowed or set()

    def allows(self, feature_id: str) -> bool:
        return feature_id in self._allowed


def _engine(tmp_path, *, pro: bool, source: str | None) -> RecorderEngine:
    policy = _Policy({FEATURE_CALLTAP} if pro else set())
    return RecorderEngine(
        out_dir=tmp_path,
        capture_method="audiotee",
        feature_policy=policy,
        prospect_source=source,
    )


def _labels(streams) -> dict[str, type]:
    return {label: type(stream) for label, stream in streams}


def test_telephony_with_feature_uses_calltap_and_mic(tmp_path) -> None:
    streams = _labels(_engine(tmp_path, pro=True, source="audiotee_call")._build_streams())
    assert streams == {"prospect": CallTapStream, "self": MicStream}


def test_free_tier_refuses_calltap_and_keeps_filtered_system_mix(tmp_path, caplog) -> None:
    engine = _engine(tmp_path, pro=False, source="audiotee_call")
    with caplog.at_level("WARNING"):
        streams = engine._build_streams()
    assert _labels(streams) == {"prospect": AudioTeeStream, "self": MicStream}
    prospect = dict(streams)["prospect"]
    assert prospect._tap_all is True
    assert "avconferenced" in prospect._exclude_processes
    assert any("calltap" in r.getMessage().lower() or "pro" in r.getMessage().lower() for r in caplog.records)


@pytest.mark.parametrize("source", [None, "blackhole", "nonsense", ""])
def test_manual_rec_keeps_system_mix_even_with_feature(tmp_path, source) -> None:
    streams = _labels(_engine(tmp_path, pro=False, source=source)._build_streams())
    assert streams == {"prospect": AudioTeeStream, "self": MicStream}
    pro_streams = _labels(_engine(tmp_path, pro=True, source=source)._build_streams())
    assert pro_streams == {"prospect": AudioTeeStream, "self": MicStream}


def test_windows_normalises_phone_call_source(tmp_path, monkeypatch) -> None:
    sentinel = object()
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(engine_mod, "build_windows_prospect_stream", lambda config: sentinel)
    monkeypatch.setattr(engine_mod, "MicStream", lambda config, device=None: "mic")
    streams = dict(_engine(tmp_path, pro=True, source="audiotee_call")._build_streams())
    assert streams == {"prospect": sentinel, "self": "mic"}


def test_dual_audio_capture_behaviour_unchanged() -> None:
    config = AudioConfig(capture_method="audiotee", prospect_source="audiotee_call")
    _mic, free = DualAudioCapture(config, feature_policy=_Policy()).create()
    assert type(free).__name__ == "BlackHoleStream"
    _mic, pro = DualAudioCapture(config, feature_policy=_Policy({FEATURE_CALLTAP})).create()
    assert isinstance(pro, CallTapStream)


def test_dual_audio_capture_free_tier_warning_reaches_callback() -> None:
    warnings: list[dict] = []
    config = AudioConfig(capture_method="audiotee", prospect_source="audiotee_call")
    DualAudioCapture(config, feature_policy=_Policy()).create(on_warning=warnings.append)
    assert [w["stream"] for w in warnings] == ["prospect"]


def test_controller_passes_resolved_source_and_env_default(tmp_path, monkeypatch) -> None:
    seen: list[str] = []

    class _Engine:
        def start(self) -> None:
            raise RuntimeError("stop here")

    def factory(source: str):
        seen.append(source)
        return _Engine()

    controller = RecordingController(AppState(), transcription=None, publish_state=_noop, on_stopped=_noop)
    monkeypatch.delenv("PROSPECT_SOURCE", raising=False)
    asyncio.run(controller.start(factory))
    asyncio.run(controller.start(factory, prospect_source="audiotee_call"))
    monkeypatch.setenv("PROSPECT_SOURCE", "audiotee_call")
    asyncio.run(controller.start(factory))
    asyncio.run(controller.start(factory, prospect_source="blackhole"))
    assert seen == ["blackhole", "audiotee_call", "audiotee_call", "blackhole"]


async def _noop(*_a, **_k) -> None:
    return None
