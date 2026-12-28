"""``transcribe_file_segments`` for the whisper.cpp backend, with a fake CLI.

No real model and no subprocess: ``_run_whisper`` is replaced with a fake that
returns the same ``CompletedProcess`` shape whisper-cli produces. This proves a
silent track (valid decode, empty output) raises ``NoSpeechError`` while a failed
or malformed run stays a plain ``RuntimeError``.
"""

from __future__ import annotations

import asyncio
import subprocess
from pathlib import Path

import pytest

from oncue.core.config import TranscriberConfig
from oncue.modules.transcriber.backends.base import NoSpeechError
from oncue.modules.transcriber.backends.whisper_cpp_backend import WhisperCppBackend


def _backend(tmp_path: Path) -> WhisperCppBackend:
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
    return WhisperCppBackend(config, temp_dir=tmp_path / "chunks")


def _patch_run(monkeypatch: pytest.MonkeyPatch, result: subprocess.CompletedProcess | None) -> None:
    monkeypatch.setattr(
        WhisperCppBackend,
        "_run_whisper",
        lambda self, *_args, **_kwargs: result,
    )


def test_valid_segments_are_parsed(tmp_path, monkeypatch):
    backend = _backend(tmp_path)
    wav = tmp_path / "call.wav"
    wav.write_bytes(b"RIFF")
    stdout = "[00:00:00.000 --> 00:00:02.000]   hallo\n[00:00:04.000 --> 00:00:05.000]   wereld\n"
    _patch_run(monkeypatch, subprocess.CompletedProcess([], 0, stdout, ""))

    segments = asyncio.run(backend.transcribe_file_segments(wav))

    assert segments == [
        {"start": 0.0, "end": 2.0, "text": "hallo"},
        {"start": 4.0, "end": 5.0, "text": "wereld"},
    ]


def test_valid_but_empty_output_raises_no_speech_error(tmp_path, monkeypatch):
    backend = _backend(tmp_path)
    wav = tmp_path / "silent.wav"
    wav.write_bytes(b"RIFF")
    _patch_run(monkeypatch, subprocess.CompletedProcess([], 0, "whisper_print_timings: total time = 1 ms\n", ""))

    with pytest.raises(NoSpeechError, match="no timestamped segments"):
        asyncio.run(backend.transcribe_file_segments(wav))


def test_non_zero_exit_is_a_plain_runtime_error(tmp_path, monkeypatch):
    backend = _backend(tmp_path)
    wav = tmp_path / "call.wav"
    wav.write_bytes(b"RIFF")
    _patch_run(monkeypatch, subprocess.CompletedProcess([], 2, "", "model exploded"))

    with pytest.raises(RuntimeError, match="model exploded") as err:
        asyncio.run(backend.transcribe_file_segments(wav))
    assert not isinstance(err.value, NoSpeechError)


def test_a_run_that_did_not_happen_is_a_plain_runtime_error(tmp_path, monkeypatch):
    backend = _backend(tmp_path)
    wav = tmp_path / "call.wav"
    wav.write_bytes(b"RIFF")
    _patch_run(monkeypatch, None)

    with pytest.raises(RuntimeError, match="did not run") as err:
        asyncio.run(backend.transcribe_file_segments(wav))
    assert not isinstance(err.value, NoSpeechError)
