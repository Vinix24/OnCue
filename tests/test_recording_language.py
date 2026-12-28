"""The notetaker picks one transcription language per recording (OI-142)."""

from __future__ import annotations

import logging
import subprocess
import wave
from pathlib import Path

import numpy as np
import pytest

import oncue.modules.transcriber.backends as backends
from oncue.modules.transcriber.backends.base import NoSpeechError
from oncue.notetaker import transcription as nt_transcription

# stderr of `whisper-cli -m ggml-large-v3-turbo-q8_0.bin -f nl.wav -l auto -dl` (vendor build, 18-12).
RECORDED_DETECT_STDERR = """\
main: processing 'nl.wav' (82479 samples, 5.2 sec), 4 threads, 1 processors, lang = auto, task = transcribe ...

whisper_full_with_state: auto-detected language: nl (p = 0.998968)

whisper_print_timings:     load time =   506.79 ms
"""


@pytest.fixture(autouse=True)
def clean_env(tmp_path, monkeypatch):
    for key in ("CALL_LANGUAGE", "CALL_LANGUAGE_SOURCE", "WHISPER_LANGUAGE", "DEFAULT_CALL_LANGUAGE"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.chdir(tmp_path)


def _wav(path: Path, *, seconds: int = 30, amplitude: float = 0.1) -> None:
    t = np.arange(seconds * 16000) / 16000
    pcm = (amplitude * np.sin(2 * np.pi * 440 * t) * 32767).astype(np.int16)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(16000)
        wf.writeframes(pcm.tobytes())


def _session(tmp_path: Path, *, mic: float = 0.1, other: float = 0.1, seconds: int = 30) -> Path:
    session = tmp_path / "session"
    session.mkdir()
    _wav(session / "self.wav", seconds=seconds, amplitude=mic)
    _wav(session / "prospect.wav", seconds=seconds, amplitude=other)
    return session


class _Stub:
    """Detector and backend in one: ``answers`` maps a track stem to successive detections."""

    def __init__(self, answers: dict[str, list]):
        self.answers = {stem: list(values) for stem, values in answers.items()}
        self.detected: list[str] = []
        self.transcribed: dict[str, str] = {}
        self.current_track = ""

    def build(self, config: dict):
        stub = self

        class Backend:
            def detect_language(self, path: Path) -> str | None:
                stem = path.name.split(".")[0]
                stub.detected.append(stem)
                value = stub.answers[stem].pop(0)
                if isinstance(value, Exception):
                    raise value
                return value

            async def transcribe_file_segments(self, path: Path) -> list[dict]:
                stub.transcribed[path.stem] = config["language"]
                # A per-window detection hears English on the weak track.
                heard = config["language"]
                if heard == "auto":
                    heard = "en" if path.stem == "prospect" else "nl"
                return [{"start": 0.0, "end": 1.0, "text": f"{path.stem} {heard}"}]

            async def stop(self) -> None:
                return None

        return Backend()


_LAST_STUB: list = []  # lets a test inspect the stub when _run raises


def _run(monkeypatch, session: Path, answers: dict[str, list]) -> _Stub:
    stub = _Stub(answers)
    _LAST_STUB[:] = [stub]
    monkeypatch.setattr(backends, "create_backend", stub.build)
    nt_transcription.transcribe_session_dir(session)
    return stub


def test_no_choice_both_tracks_use_the_microphone_language(tmp_path, monkeypatch):
    session = _session(tmp_path)
    stub = _run(monkeypatch, session, {"self": ["nl"], "prospect": ["en"]})
    assert stub.transcribed == {"self": "nl", "prospect": "nl"}
    assert stub.detected == ["self"]


@pytest.mark.parametrize(
    "answers,expected",
    [
        (["de", "en", "de", "de", "en"], "de"),
        (["en", None, None, None, None], "en"),
        (["en", "de", "en", "de", None], "nl"),
        ([None] * 5, "nl"),
    ],
)
def test_majority_vote_tie_or_no_answer_falls_back(tmp_path, monkeypatch, answers, expected):
    session = _session(tmp_path, seconds=180)
    stub = _run(monkeypatch, session, {"self": answers})
    assert len(stub.detected) == 5
    assert set(stub.transcribed.values()) == {expected}


def test_silent_microphone_detects_on_the_other_track(tmp_path, monkeypatch, caplog):
    session = _session(tmp_path, mic=0.0)
    with caplog.at_level(logging.INFO):
        stub = _run(monkeypatch, session, {"prospect": ["de"]})
    assert stub.detected == ["prospect"]
    assert set(stub.transcribed.values()) == {"de"}
    lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("Recording language")]
    assert lines == ["Recording language for session: de (detected on prospect.wav, votes {'de': 1})"]


def test_fully_silent_recording_picks_the_default_without_detecting_and_transcribes_nothing(
    tmp_path, monkeypatch, caplog
):
    session = _session(tmp_path, mic=0.0, other=0.0)
    with caplog.at_level(logging.INFO), pytest.raises(NoSpeechError):
        _run(monkeypatch, session, {})
    stub = _LAST_STUB[0]
    assert stub.detected == []
    assert stub.transcribed == {}
    lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("Recording language")]
    assert len(lines) == 1
    assert lines[0].startswith("Recording language for session: nl (")


def test_unreadable_microphone_track_detects_on_the_other_track(tmp_path, monkeypatch, caplog):
    session = _session(tmp_path)
    (session / "self.wav").write_bytes(b"not a wav")
    stub = _run(monkeypatch, session, {"prospect": ["de"]})
    assert stub.detected == ["prospect"]
    assert "Could not sample" in caplog.text


@pytest.mark.parametrize(
    "env,expected",
    [
        ({"CALL_LANGUAGE": "en", "CALL_LANGUAGE_SOURCE": "user"}, "en"),
        ({"WHISPER_LANGUAGE": "de"}, "de"),
    ],
)
def test_user_choice_skips_detection(tmp_path, monkeypatch, env, expected):
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    stub = _run(monkeypatch, _session(tmp_path), {})
    assert stub.detected == []
    assert set(stub.transcribed.values()) == {expected}


@pytest.mark.parametrize("answer", [None, "fr", "nn", "", OSError("boom"), ValueError("bad")])
def test_failed_or_unsupported_detection_uses_the_default(tmp_path, monkeypatch, answer):
    stub = _run(monkeypatch, _session(tmp_path), {"self": [answer]})
    assert set(stub.transcribed.values()) == {"nl"}


def test_default_call_language_setting_is_reused(tmp_path, monkeypatch):
    monkeypatch.setenv("DEFAULT_CALL_LANGUAGE", "de")
    stub = _run(monkeypatch, _session(tmp_path), {"self": [None]})
    assert set(stub.transcribed.values()) == {"de"}


def test_backend_without_detection_uses_the_default(tmp_path, monkeypatch, caplog):
    seen: list[str] = []

    class Plain:
        async def transcribe_file_segments(self, path: Path) -> list[dict]:
            return [{"start": 0.0, "end": 1.0, "text": "hallo"}]

        async def stop(self) -> None:
            return None

    monkeypatch.setattr(backends, "create_backend", lambda config: seen.append(config["language"]) or Plain())
    with caplog.at_level(logging.INFO):
        nt_transcription.transcribe_session_dir(_session(tmp_path))
    assert seen[-1] == "nl"
    assert "(default: Plain has no language detection)" in caplog.text


def _whisper_cpp(tmp_path: Path):
    from oncue.core.config import TranscriberConfig
    from oncue.modules.transcriber.backends.whisper_cpp_backend import WhisperCppBackend

    binary = tmp_path / "whisper-cli"
    binary.write_text("#!/bin/sh\n")
    binary.chmod(0o755)
    model = tmp_path / "model.bin"
    model.write_bytes(b"x")
    return WhisperCppBackend(
        TranscriberConfig(
            backend="whisper.cpp", whisper_cpp_binary=str(binary), whisper_cpp_model_path=str(model), language="auto"
        )
    )


def test_whisper_cpp_detect_language_parses_the_recorded_output(tmp_path, monkeypatch):
    commands: list[list[str]] = []

    def fake_run(command, **kwargs):
        commands.append(command)
        return subprocess.CompletedProcess(command, 0, "", RECORDED_DETECT_STDERR)

    monkeypatch.setattr(subprocess, "run", fake_run)
    assert _whisper_cpp(tmp_path).detect_language(tmp_path / "a.wav") == "nl"
    assert "-dl" in commands[0] and commands[0][commands[0].index("-l") + 1] == "auto"


@pytest.mark.parametrize(
    "outcome",
    [
        subprocess.CompletedProcess([], 1, "", RECORDED_DETECT_STDERR),
        subprocess.CompletedProcess([], 0, "", "whisper_print_timings: load time = 1 ms\n"),
        subprocess.TimeoutExpired("whisper-cli", 1),
        OSError("cannot execute"),
    ],
)
def test_whisper_cpp_detect_language_failure_is_no_answer(tmp_path, monkeypatch, outcome, caplog):
    def fake_run(command, **kwargs):
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(subprocess, "run", fake_run)
    assert _whisper_cpp(tmp_path).detect_language(tmp_path / "a.wav") is None
    assert "whisper.cpp" in caplog.text
