"""WHISPER_MODEL reaches mlx live and report re-transcription; the notetaker fallback works."""

from __future__ import annotations

import asyncio
import logging
import sys
import types
import wave
from pathlib import Path

import numpy as np
import pytest

from oncue.core.config import TranscriberConfig
from oncue.modules.transcriber.__main__ import _backend_config
from oncue.modules.transcriber.backends.mlx_backend import MlxWhisperBackend
from oncue.modules.transcriber.backends.model_names import resolve_mlx_repo
from oncue.notetaker import i18n as nt_i18n
from oncue.notetaker import transcription as nt_transcription


def _tone_wav(path: Path, *, seconds: float = 0.5, rate: int = 16000) -> Path:
    samples = (0.1 * np.sin(2 * np.pi * 440 * np.arange(int(seconds * rate)) / rate)).astype(np.float32)
    pcm = (samples * 32767).astype(np.int16)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(pcm.tobytes())
    return path


def test_live_mlx_backend_config_follows_whisper_model():
    config = TranscriberConfig(model="large-v3", backend="mlx-whisper", language="nl")

    backend_config = _backend_config("direct", config)

    assert backend_config["backend"] == "mlx-whisper"
    assert backend_config["model_repo"] == resolve_mlx_repo("large-v3")


def test_live_whisper_cpp_config_is_unchanged():
    config = TranscriberConfig(model="large-v3", backend="whisper.cpp", language="nl")

    backend_config = _backend_config("whisper.cpp", config)

    assert "model_repo" not in backend_config
    assert backend_config["whisper_cpp_model_path"] == config.whisper_cpp_model_path


def test_report_self_batch_follows_whisper_model(tmp_path, monkeypatch):
    from oncue.modules.reports import __main__ as reports

    wav = _tone_wav(tmp_path / "self.wav", seconds=0.05)
    captured: dict = {}

    class _Backend:
        async def warmup(self) -> None:
            return None

        async def transcribe(self, _audio) -> str:
            return ""

        async def stop(self) -> None:
            return None

    def _fake_create(config):
        captured.update(config)
        return _Backend()

    monkeypatch.setattr(reports, "create_backend", _fake_create)
    monkeypatch.setenv("WHISPER_MODEL", "large-v3")
    monkeypatch.setenv("WHISPER_BACKEND", "mlx-whisper")
    monkeypatch.setattr("oncue.core.config.load_env", lambda *_a, **_k: None)

    asyncio.run(reports._batch_transcribe_self_wav(wav))

    assert captured["model_repo"] == resolve_mlx_repo("large-v3")


def test_whisper_cpp_fallback_transcribes_a_notetaker_session(tmp_path, monkeypatch, caplog):
    from oncue.modules.transcriber.backends import (
        _mlx_whisper_unusable_reason,
        create_backend,
    )

    if _mlx_whisper_unusable_reason() is not None:
        pytest.skip("mlx-whisper is not usable on this machine, so the fallback must refuse")

    session = tmp_path / "20260101-120000"
    session.mkdir()
    _tone_wav(session / "prospect.wav", seconds=0.5)
    _tone_wav(session / "self.wav", seconds=1.5)
    (session / "metadata.json").write_text('{"duration_ms": 6000}', encoding="utf-8")

    missing = tmp_path / "missing" / "whisper-cli"
    backend = create_backend({"backend": "whisper.cpp", "language": "nl", "whisper_cpp_binary": str(missing)})
    assert isinstance(backend, MlxWhisperBackend)

    fake_mlx = types.ModuleType("mlx_whisper")

    def _transcribe(audio, **_kwargs):
        # The two tracks have different lengths, so each gets a distinct line and
        # the speaker-bleed filter keeps both instead of reading one as echo.
        if len(audio) > 16000:
            return {
                "text": "dank",
                "segments": [{"start": 5.0, "end": 6.0, "text": "dank"}],
            }
        return {
            "text": "hallo wereld",
            "segments": [
                {"start": 0.0, "end": 1.0, "text": "hallo"},
                {"start": 2.0, "end": 3.0, "text": "wereld"},
            ],
        }

    fake_mlx.transcribe = _transcribe
    monkeypatch.setitem(sys.modules, "mlx_whisper", fake_mlx)

    monkeypatch.setattr(nt_transcription, "build_backend", lambda *_: backend)
    monkeypatch.setattr(nt_i18n, "language", lambda: "nl")
    caplog.set_level(logging.INFO)

    transcript_path = nt_transcription.transcribe_session_dir(session)

    content = transcript_path.read_text(encoding="utf-8")
    assert "[00:00] Gesprekspartner: hallo" in content
    assert "[00:02] Gesprekspartner: wereld" in content
    assert "[00:05] Ik: dank" in content
    assert "Transcribed session 20260101-120000 with MlxWhisperBackend" in caplog.text
