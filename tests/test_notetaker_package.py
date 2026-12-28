"""The notetaker helpers in the package."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from oncue.notetaker import i18n, recovery, sessions, transcription

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_recover_sessions_on_a_missing_folder_does_nothing(tmp_path: Path) -> None:
    calls: list[Path] = []
    recovery.recover_sessions(tmp_path / "missing", lambda d, loop: calls.append(d), None)
    assert calls == []


def test_recover_sessions_requeues_a_pending_session_through_the_given_enqueue(tmp_path: Path) -> None:
    from oncue.core.recording_library import PENDING_MARKER

    folder = tmp_path / "20261108-140300"
    folder.mkdir()
    (folder / PENDING_MARKER).touch()
    queued: list[tuple[Path, object]] = []
    loop = asyncio.new_event_loop()
    try:
        recovery.recover_sessions(tmp_path, lambda d, lp: queued.append((d, lp)), loop)
    finally:
        loop.close()
    assert queued == [(folder, loop)]


def test_repair_wav_refuses_a_file_that_is_not_a_wav(tmp_path: Path) -> None:
    bad = tmp_path / "x.wav"
    bad.write_bytes(b"not a wav file at all")
    with pytest.raises(ValueError):
        recovery.repair_wav(bad)


def test_a_failed_marker_write_is_logged_not_raised(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    sessions.write_marker(tmp_path / "missing-dir")
    assert "Could not write" in caplog.text


def test_transcribing_a_folder_without_audio_is_a_failure(tmp_path: Path) -> None:
    with pytest.raises(RuntimeError):
        transcription.transcribe_session_dir(tmp_path)


def test_an_unknown_language_falls_back_to_english(monkeypatch: pytest.MonkeyPatch) -> None:
    from oncue.core.config import I18nConfig

    monkeypatch.setattr(I18nConfig, "from_env", classmethod(lambda cls: I18nConfig(language="ja")))
    assert i18n.language() == "en"
