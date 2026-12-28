"""``transcribe_file_segments`` for the mlx-whisper backend.

The real model is never loaded here: ``mlx_whisper`` is replaced in
``sys.modules``, so these tests need no network and no model download. The one
test that runs a real model is skipped unless ``RUN_REAL_MLX_TESTS=1``.
"""

from __future__ import annotations

import asyncio
import os
import platform
import subprocess
import sys
import wave
from pathlib import Path

import numpy as np
import pytest

from oncue.core.config import TranscriberConfig
from oncue.modules.transcriber.backends.base import NoSpeechError
from oncue.modules.transcriber.backends.mlx_backend import MlxWhisperBackend
from oncue.modules.transcriber.backends.whisper_cpp_backend import WhisperCppBackend
from oncue.modules.transcriber.postcall import transcribe_session


def _tone_wav(path: Path, *, seconds: float = 0.5, rate: int = 16000) -> Path:
    samples = (0.1 * np.sin(2 * np.pi * 440 * np.arange(int(seconds * rate)) / rate)).astype(np.float32)
    pcm = (samples * 32767).astype(np.int16)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(pcm.tobytes())
    return path


def _inject_mlx(monkeypatch: pytest.MonkeyPatch, result: dict) -> dict:
    captured: dict = {}

    class _FakeMlxWhisper:
        @staticmethod
        def transcribe(_audio, **kwargs):
            captured.update(kwargs)
            return result

    monkeypatch.setitem(sys.modules, "mlx_whisper", _FakeMlxWhisper())
    return captured


def _whisper_cpp_backend(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stdout: str) -> WhisperCppBackend:
    binary = tmp_path / "whisper-cli"
    model = tmp_path / "model.bin"
    binary.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    binary.chmod(0o755)
    model.write_text("model", encoding="utf-8")
    config = TranscriberConfig(
        whisper_cpp_binary=str(binary),
        whisper_cpp_model_path=str(model),
        whisper_cpp_server_enabled=False,
        language="nl",
        vocabulary_enabled=False,
    )
    backend = WhisperCppBackend(config, temp_dir=tmp_path / "chunks")
    monkeypatch.setattr(
        backend,
        "_run_whisper",
        lambda *_args, **_kwargs: subprocess.CompletedProcess([], 0, stdout, ""),
    )
    return backend


def test_file_segments_returns_ordered_start_end_text(tmp_path, monkeypatch):
    wav = _tone_wav(tmp_path / "call.wav")
    captured = _inject_mlx(
        monkeypatch,
        {
            "text": " hallo wereld ",
            "segments": [
                {"start": 4.0, "end": 5.0, "text": " wereld "},
                {"start": 0.0, "end": 2.0, "text": " hallo "},
            ],
        },
    )
    backend = MlxWhisperBackend(model_repo="mlx-community/whisper-tiny-mlx", language="nl")

    segments = asyncio.run(backend.transcribe_file_segments(wav))

    assert segments == [
        {"start": 0.0, "end": 2.0, "text": "hallo"},
        {"start": 4.0, "end": 5.0, "text": "wereld"},
    ]
    assert captured["path_or_hf_repo"] == "mlx-community/whisper-tiny-mlx"
    assert captured["language"] == "nl"


def test_mlx_segments_render_the_same_transcript_as_whisper_cpp(tmp_path, monkeypatch):
    mlx_dir = tmp_path / "mlx"
    cpp_dir = tmp_path / "cpp"
    for directory in (mlx_dir, cpp_dir):
        directory.mkdir()
        # One channel only: the speaker-bleed filter would drop a second identical
        # channel, which would hide the shape this test compares.
        _tone_wav(directory / "prospect.wav")

    _inject_mlx(
        monkeypatch,
        {
            "text": "",
            "segments": [
                {"start": 0.0, "end": 2.0, "text": "hallo"},
                {"start": 4.0, "end": 5.0, "text": "wereld"},
            ],
        },
    )
    mlx_backend = MlxWhisperBackend(language="nl")
    cpp_stdout = "[00:00:00.000 --> 00:00:02.000]   hallo\n[00:00:04.000 --> 00:00:05.000]   wereld\n"
    cpp_backend = _whisper_cpp_backend(tmp_path, monkeypatch, cpp_stdout)

    mlx_transcript = asyncio.run(transcribe_session(mlx_dir, mlx_backend))
    cpp_transcript = asyncio.run(transcribe_session(cpp_dir, cpp_backend))

    assert mlx_transcript == cpp_transcript
    assert mlx_transcript.splitlines() == [
        "[00:00] PROSPECT: hallo",
        "[00:04] PROSPECT: wereld",
    ]


def test_empty_but_valid_segments_raise_no_speech_error(tmp_path, monkeypatch):
    wav = _tone_wav(tmp_path / "silent.wav")
    _inject_mlx(monkeypatch, {"text": "", "segments": []})
    backend = MlxWhisperBackend()

    with pytest.raises(NoSpeechError, match="no timestamped segments"):
        asyncio.run(backend.transcribe_file_segments(wav))


def test_malformed_result_raises_a_plain_runtime_error(tmp_path, monkeypatch):
    wav = _tone_wav(tmp_path / "silent.wav")
    backend = MlxWhisperBackend()

    # A decode that reports text but no 'segments' list is malformed, not silence.
    _inject_mlx(monkeypatch, {"text": "hallo"})
    with pytest.raises(RuntimeError, match="no 'segments' list") as err:
        asyncio.run(backend.transcribe_file_segments(wav))
    assert not isinstance(err.value, NoSpeechError)

    # A non-object result is malformed too.
    _inject_mlx(monkeypatch, [{"start": 0.0, "end": 1.0, "text": "hallo"}])
    with pytest.raises(RuntimeError, match="expected an object") as err:
        asyncio.run(backend.transcribe_file_segments(wav))
    assert not isinstance(err.value, NoSpeechError)


def test_raw_segments_that_all_are_malformed_raise_a_plain_runtime_error(tmp_path, monkeypatch):
    wav = _tone_wav(tmp_path / "silent.wav")
    backend = MlxWhisperBackend()

    # A non-empty raw list whose entries are malformed is not silence: the
    # decode produced unusable data, so the track must fail loudly. A well-formed
    # entry with no text is EMPTY (silence), not malformed, and is covered below.
    _inject_mlx(
        monkeypatch,
        {
            "text": "hallo",
            "segments": [
                {"start": "nope", "end": 1.0, "text": "hallo"},  # non-numeric start
                {"start": 0.0, "end": None, "text": "hallo"},  # non-numeric end
                {"start": 0.0, "text": "hallo"},  # missing end
                "not a segment",  # not an object
            ],
        },
    )

    with pytest.raises(RuntimeError, match="none was usable") as err:
        asyncio.run(backend.transcribe_file_segments(wav))
    assert not isinstance(err.value, NoSpeechError)
    assert str(wav) in str(err.value)


def test_all_blank_text_segments_raise_no_speech_error(tmp_path, monkeypatch):
    wav = _tone_wav(tmp_path / "silent.wav")
    backend = MlxWhisperBackend()

    # whisper returns exactly this for silence: well-formed timestamps with
    # empty or whitespace-only text. That is silence, not malformed output.
    _inject_mlx(
        monkeypatch,
        {
            "text": "",
            "segments": [
                {"start": 0.0, "end": 1.0, "text": ""},
                {"start": 1.0, "end": 2.0, "text": "   "},
                {"start": 2.0, "end": 3.0},  # missing text
            ],
        },
    )

    with pytest.raises(NoSpeechError, match="may be silent"):
        asyncio.run(backend.transcribe_file_segments(wav))


def test_non_numeric_start_with_no_usable_segment_raises_a_plain_runtime_error(tmp_path, monkeypatch):
    wav = _tone_wav(tmp_path / "silent.wav")
    backend = MlxWhisperBackend()

    _inject_mlx(
        monkeypatch,
        {"text": "", "segments": [{"start": "nope", "end": 1.0, "text": "hallo"}]},
    )

    with pytest.raises(RuntimeError, match="none was usable") as err:
        asyncio.run(backend.transcribe_file_segments(wav))
    assert not isinstance(err.value, NoSpeechError)


def test_mixed_blank_and_usable_entries_return_the_usable_ones(tmp_path, monkeypatch):
    wav = _tone_wav(tmp_path / "call.wav")
    backend = MlxWhisperBackend()

    _inject_mlx(
        monkeypatch,
        {
            "text": "hallo",
            "segments": [
                {"start": 2.0, "end": 3.0, "text": "   "},  # EMPTY, skipped
                {"start": 0.0, "end": 1.0, "text": " hallo "},  # usable
                {"start": 3.0, "end": 4.0},  # EMPTY, skipped
            ],
        },
    )

    segments = asyncio.run(backend.transcribe_file_segments(wav))

    assert segments == [{"start": 0.0, "end": 1.0, "text": "hallo"}]


def test_file_segments_raise_when_the_decode_fails(tmp_path, monkeypatch):
    wav = _tone_wav(tmp_path / "call.wav")

    class _Boom:
        @staticmethod
        def transcribe(_audio, **_kwargs):
            raise ValueError("decoder exploded")

    monkeypatch.setitem(sys.modules, "mlx_whisper", _Boom())
    backend = MlxWhisperBackend()

    with pytest.raises(RuntimeError, match="mlx-whisper file transcription failed") as err:
        asyncio.run(backend.transcribe_file_segments(wav))
    assert str(wav) in str(err.value)


@pytest.mark.skipif(
    sys.platform != "darwin" or platform.machine() != "arm64",
    reason="real mlx-whisper needs Apple Silicon macOS",
)
def test_real_mlx_model_returns_segments_from_a_generated_tone(tmp_path):
    if os.environ.get("RUN_REAL_MLX_TESTS") != "1":
        pytest.skip("set RUN_REAL_MLX_TESTS=1 to run the real mlx-whisper model")
    pytest.importorskip("mlx_whisper")
    wav = _tone_wav(tmp_path / "tone.wav", seconds=1.0)
    backend = MlxWhisperBackend(model_repo="mlx-community/whisper-tiny-mlx", language="nl")

    segments = asyncio.run(asyncio.wait_for(backend.transcribe_file_segments(wav), timeout=180.0))

    assert segments
    assert all({"start", "end", "text"} <= set(segment) for segment in segments)
