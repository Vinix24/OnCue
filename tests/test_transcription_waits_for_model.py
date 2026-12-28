"""A missing speech model makes a transcription job wait; it never fails the session (OI-140)."""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path

import pytest

from oncue.core import model_download
from oncue.modules.transcriber.backends import TranscriberModelNotReadyError
from oncue.notetaker import recovery
from oncue.server import transcription as server_transcription
from oncue.server.state import AppState
from oncue.server.transcription import TranscriptionQueue

PENDING = ".transcribe-pending"
FAILED = "transcription-failed.txt"


@pytest.fixture
def model(tmp_path, monkeypatch) -> Path:
    """The model file the real ModelDownloader status looks at; missing until a test writes it."""
    target = tmp_path / "model.bin"
    monkeypatch.setattr(model_download, "model_path", lambda: target)
    monkeypatch.setenv("WHISPER_CPP_MODEL_PATH", str(target))
    monkeypatch.setattr(server_transcription, "MODEL_POLL_S", 0.01, raising=False)
    return target


@pytest.fixture
def state():
    app_state = AppState()
    yield app_state
    app_state.closing = True  # lets a waiting worker thread end


def _until(condition: Callable[[], bool]) -> None:
    deadline = time.monotonic() + 5
    while not condition():
        assert time.monotonic() < deadline, "condition not reached"
        time.sleep(0.01)


def _pending_session(base: Path) -> Path:
    session = base / "sessions" / "20261218-100000"
    session.mkdir(parents=True)
    (session / PENDING).touch()
    return session


def _needs_model(model: Path, attempts: list[int]):
    def transcribe(session_dir: Path, _progress=None) -> Path:
        attempts.append(1)
        if not model.exists():
            raise TranscriberModelNotReadyError("model not on disk, wait for the download")
        target = session_dir / "transcript.md"
        target.write_text("done", encoding="utf-8")
        return target

    return transcribe


def test_recovered_session_waits_for_the_model_and_is_transcribed(tmp_path, monkeypatch, model, state) -> None:
    attempts: list[int] = []
    monkeypatch.setattr(server_transcription, "transcribe_session_dir", _needs_model(model, attempts))
    monkeypatch.setattr(server_transcription, "keep_audio", lambda: True)
    session = _pending_session(tmp_path)
    queue = TranscriptionQueue(state, lambda _loop: None)

    recovery.recover_sessions(session.parent, queue.enqueue, None)
    _until(lambda: getattr(state.transcription, "waiting_for_model", False) or (session / FAILED).exists())

    assert not (session / FAILED).exists()
    assert (session / PENDING).exists()
    assert state.transcription.progress is None and state.transcription.latest is None
    assert queue.pending == 1
    time.sleep(0.05)
    assert len(attempts) == 1  # no retry while the model is missing

    model.write_bytes(b"model")
    _until(lambda: queue.pending == 0)

    assert (session / "transcript.md").exists()
    assert not (session / PENDING).exists() and not (session / FAILED).exists()
    assert state.transcription.waiting_for_model is False
    assert state.transcription.latest["status"] == "ready"


def test_model_not_ready_keeps_the_marker_and_shutdown_ends_the_wait(tmp_path, monkeypatch, model, state) -> None:
    attempts: list[int] = []
    monkeypatch.setattr(server_transcription, "transcribe_session_dir", _needs_model(model, attempts))
    session = _pending_session(tmp_path)
    queue = TranscriptionQueue(state, lambda _loop: None)
    queue.enqueue(session, None)
    _until(lambda: state.transcription.waiting_for_model)

    state.closing = True
    _until(lambda: queue.pending == 0)

    assert (session / PENDING).exists()
    assert not (session / FAILED).exists()
    assert state.transcription.latest is None


def test_a_failed_download_keeps_the_session_waiting(tmp_path, monkeypatch, model, state) -> None:
    def refuse(*_args, **_kwargs) -> None:
        raise ConnectionError("offline")

    monkeypatch.setattr(model_download, "download", refuse)
    downloader = model_download.ModelDownloader()
    downloader.ensure()
    _until(lambda: downloader.status()["state"] == "failed")
    monkeypatch.setattr(server_transcription, "transcribe_session_dir", _needs_model(model, []))
    session = _pending_session(tmp_path)
    queue = TranscriptionQueue(state, lambda _loop: None)
    queue.enqueue(session, None)
    _until(lambda: state.transcription.waiting_for_model)
    time.sleep(0.05)

    assert (session / PENDING).exists() and not (session / FAILED).exists()
    assert queue.pending == 1


def test_a_real_failure_after_the_wait_still_fails_the_session(tmp_path, monkeypatch, model, state) -> None:
    def transcribe(_session_dir: Path, _progress=None) -> Path:
        if not model.exists():
            raise TranscriberModelNotReadyError("not yet")
        raise RuntimeError("whisper binary not found")

    monkeypatch.setattr(server_transcription, "transcribe_session_dir", transcribe)
    session = _pending_session(tmp_path)
    queue = TranscriptionQueue(state, lambda _loop: None)
    queue.enqueue(session, None)
    _until(lambda: state.transcription.waiting_for_model)

    model.write_bytes(b"model")
    _until(lambda: queue.pending == 0)

    assert (session / FAILED).read_text(encoding="utf-8") == "RuntimeError: whisper binary not found\n"
    assert not (session / PENDING).exists()


def test_the_state_message_says_the_session_waits_for_the_model(tmp_path) -> None:
    from oncue.server.lifecycle import ServerRuntime

    state = AppState()
    runtime = ServerRuntime(state, tmp_path, "audiotee")
    assert runtime.state_message()["waiting_for_model"] is False
    state.transcription.waiting_for_model = True
    state.transcription.jobs.put((tmp_path, None))
    message = runtime.state_message()
    assert (message["phase"], message["waiting_for_model"]) == ("transcribing", True)



@pytest.fixture
def configured(tmp_path, monkeypatch, model) -> Path:
    """A WHISPER_CPP_MODEL_PATH that differs from the downloader's default path (``model``)."""
    target = tmp_path / "configured.bin"
    monkeypatch.setenv("WHISPER_CPP_MODEL_PATH", str(target))
    return target


def test_a_configured_model_ends_the_wait_without_the_default_file(
    tmp_path, monkeypatch, model, configured, state
) -> None:
    monkeypatch.setattr(server_transcription, "transcribe_session_dir", _needs_model(configured, []))
    monkeypatch.setattr(server_transcription, "keep_audio", lambda: True)
    session = _pending_session(tmp_path)
    queue = TranscriptionQueue(state, lambda _loop: None)
    queue.enqueue(session, None)
    _until(lambda: state.transcription.waiting_for_model)

    configured.write_bytes(b"model")
    _until(lambda: queue.pending == 0)

    assert not model.exists()
    assert (session / "transcript.md").exists()


def test_the_default_file_does_not_end_the_wait_for_a_configured_model(
    tmp_path, monkeypatch, model, configured, state
) -> None:
    model.write_bytes(b"model")
    attempts: list[int] = []
    monkeypatch.setattr(server_transcription, "transcribe_session_dir", _needs_model(configured, attempts))
    session = _pending_session(tmp_path)
    queue = TranscriptionQueue(state, lambda _loop: None)
    queue.enqueue(session, None)
    _until(lambda: state.transcription.waiting_for_model)
    time.sleep(0.1)

    assert len(attempts) == 1 and queue.pending == 1
    assert (session / PENDING).exists() and not (session / FAILED).exists()


def test_an_unresolvable_model_path_fails_the_session_visibly(tmp_path, monkeypatch, model, state) -> None:
    def transcribe(_session_dir: Path, _progress=None) -> Path:
        if not attempts:
            attempts.append(1)
            raise TranscriberModelNotReadyError("not yet")
        raise ValueError("unknown WHISPER_MODEL")

    def broken() -> Path:
        raise ValueError("unknown WHISPER_MODEL")

    attempts: list[int] = []
    monkeypatch.setattr(server_transcription, "transcribe_session_dir", transcribe)
    monkeypatch.setattr(server_transcription, "whisper_cpp_model_file", broken)
    session = _pending_session(tmp_path)
    queue = TranscriptionQueue(state, lambda _loop: None)
    queue.enqueue(session, None)
    _until(lambda: queue.pending == 0)

    assert (session / FAILED).read_text(encoding="utf-8") == "ValueError: unknown WHISPER_MODEL\n"
