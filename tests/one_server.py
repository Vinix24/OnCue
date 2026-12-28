"""One shared fixture for the tests that drive the one server's notetaker routes.

``one_server`` builds the app from ``create_app`` with the recorder engine replaced by ``FakeEngine``,
the sessions folder in ``tmp_path`` and the first-start wizard finished. Nothing binds a port: the
tests talk to it through ``TestClient``.
"""

from __future__ import annotations

import json
import wave
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from oncue.audio.recorder_engine import EngineSnapshot, StreamSnapshot
from oncue.core import first_start
from oncue.notetaker import i18n as nt_i18n
from oncue.notetaker import transcription as nt_transcription
from oncue.server import lifecycle
from oncue.server.app import create_app
from oncue.server.state import reset_state_for_tests
from oncue.websocket import hub

SESSION_ID = "20261108-140300"
PORT = 8791
BASE = f"http://127.0.0.1:{PORT}"
GOOD_ORIGIN = {"origin": BASE}
# TestClient always sends Host "testserver" on websockets, whatever the base_url.
WS_HOST = {"host": f"127.0.0.1:{PORT}"}
WS_GOOD = {**GOOD_ORIGIN, **WS_HOST}
EVIL_ORIGIN = {"origin": "http://evil.example"}
# The recording gate waits for the first-start wizard; these tests exercise the recording itself.
STATES_COMPLETE = (
    '{"privacy_version": 1, "privacy_accepted_at": "2026-11-01T10:00:00+00:00", '
    '"completed_at": "2026-11-01T10:00:01+00:00"}'
)


def _write_wav(path: Path) -> None:
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(16000)
        wf.writeframes(b"\x00\x10" * 1600)  # audible: a silent track is not transcribed


class FakeEngine:
    """Stands in for RecorderEngine: no audio devices, writes a real session dir on stop."""

    session_dir: Path
    auto_stop_s: int | None = None

    def __init__(self, **_kwargs) -> None:
        self.elapsed = 12.3
        self.paused = False
        self._markers: list[int] = []

    @property
    def markers(self) -> list[int]:
        return list(self._markers)

    def pause(self) -> bool:
        changed = not self.paused
        self.paused = True
        return changed

    def resume(self) -> bool:
        changed = self.paused
        self.paused = False
        return changed

    def add_marker(self) -> bool:
        self._markers.append(int(self.elapsed * 1000))
        return True

    def start(self) -> Path:
        self.session_dir.mkdir(parents=True, exist_ok=True)
        return self.session_dir

    def snapshot(self) -> EngineSnapshot:
        return EngineSnapshot(
            recording=True,
            elapsed_s=self.elapsed,
            directory=str(self.session_dir),
            streams=[
                StreamSnapshot("prospect", -30.0, -20.0, False, True),
                StreamSnapshot("self", -40.0, -25.0, False, True),
            ],
            paused=self.paused,
            auto_stop_s=self.auto_stop_s,
        )

    def stop(self) -> Path:
        self.session_dir.mkdir(parents=True, exist_ok=True)
        _write_wav(self.session_dir / "self.wav")
        _write_wav(self.session_dir / "prospect.wav")
        metadata: dict = {"duration_ms": 754000}
        if self.auto_stop_s is not None:
            metadata["auto_stop"] = {"reason": "silence", "silence_s": self.auto_stop_s, "offset_ms": 754000}
        (self.session_dir / "metadata.json").write_text(json.dumps(metadata))
        return self.session_dir


class FakeBackend:
    def __init__(self, segments: dict[str, list[dict]] | None = None, error: Exception | None = None) -> None:
        self.segments = segments or {}
        self.error = error
        self.stopped = False

    async def transcribe_file_segments(self, path: Path) -> list[dict]:
        if self.error is not None:
            raise self.error
        return self.segments.get(path.stem, [])

    async def stop(self) -> None:
        self.stopped = True


def build_one_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, language: str | None = "nl", **create_kwargs
) -> SimpleNamespace:
    """The one app on a temporary sessions folder; patch ``feature_policy`` and friends before calling this."""
    reset_state_for_tests()
    first_start_file = tmp_path / "first_start.json"
    first_start_file.write_text(STATES_COMPLETE, encoding="utf-8")
    monkeypatch.setattr(first_start, "default_path", lambda: first_start_file)
    monkeypatch.setattr(lifecycle, "RecorderEngine", FakeEngine)
    if language is not None:  # None leaves the language to LANGUAGE in the environment
        monkeypatch.setattr(nt_i18n, "language", lambda: language)
    monkeypatch.setattr(hub, "start_pro_license_heartbeat", lambda: SimpleNamespace(stop=lambda: None))
    monkeypatch.setenv("AUTOSTART_MONITOR_ENABLED", "false")
    app = create_app(port=PORT, **create_kwargs)
    runtime = app.state.runtime
    sessions = tmp_path / "sessions"
    sessions.mkdir(exist_ok=True)
    runtime.sessions_dir = sessions
    FakeEngine.session_dir = sessions / SESSION_ID
    return SimpleNamespace(
        app=app,
        runtime=runtime,
        state=runtime.state,
        OUT_DIR=str(sessions),
        sessions=sessions,
        transcribe_session_dir=nt_transcription.transcribe_session_dir,
        first_start_file=first_start_file,
    )


@pytest.fixture
def rs(tmp_path, monkeypatch):
    yield build_one_server(tmp_path, monkeypatch)
    reset_state_for_tests()


@pytest.fixture
def client(rs):
    with TestClient(rs.app, base_url=BASE, client=("127.0.0.1", 50000)) as c:
        yield c


def jobs(rs):
    """The transcription queue the state holds now (it is replaced when the state is reset)."""
    return rs.state.transcription.jobs


def use_backend(monkeypatch: pytest.MonkeyPatch, backend: FakeBackend) -> FakeBackend:
    monkeypatch.setattr(nt_transcription, "build_backend", lambda *_: backend)
    return backend


def can_reveal(rs, monkeypatch: pytest.MonkeyPatch, value: bool) -> None:
    """Make the Show-in-Finder routes see a Mac (or not) without touching ``sys.platform``."""
    original = rs.runtime.state_message
    monkeypatch.setattr(rs.runtime, "state_message", lambda: {**original(), "can_reveal": value})


def recv_until(ws, predicate, limit: int = 200) -> dict:
    for _ in range(limit):
        msg = ws.receive_json()
        if predicate(msg):
            return msg
    raise AssertionError("expected message never arrived")
