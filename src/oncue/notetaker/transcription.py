"""Transcribing a session folder and removing its audio afterwards (moved from scripts/record_server.py)."""

from __future__ import annotations

import asyncio
import datetime as _dt
import json
import logging
import os
from pathlib import Path

from oncue.core.audit_ledger import get_audit_writer
from oncue.core.recording_library import (
    NOTETAKER_AUDIO_LABELS,
    PENDING_MARKER,
    RECORDING_MARKER,
    TRANSCRIPT_NAME,
    read_json,
)
from oncue.notetaker import i18n as nt_i18n
from oncue.notetaker.i18n import HEADER_TEXT, NOTETAKER_LABELS, msg
from oncue.notetaker.recording_language import chosen_language, recording_language
from oncue.notetaker.sessions import (
    auto_stop_line,
    render_transcript_md,
    session_markers,
    session_tap_notes,
)
from oncue.notetaker.transcribe_progress import TranscriptionProgress

logger = logging.getLogger("oncue.record_server")


def _backend_config():
    from oncue.core.config import TranscriberConfig, load_env

    load_env()
    return TranscriberConfig.from_env()


def whisper_cpp_model_file() -> Path:
    """The model file the whisper.cpp backend from ``build_backend()`` loads."""
    return Path(_backend_config().whisper_cpp_model_path).expanduser()


def build_backend(language: str | None = None):
    """Backend from the normal env config, exactly like scripts/post_process_call.py."""
    from oncue.modules.transcriber.backends import create_backend
    from oncue.modules.transcriber.backends.model_names import resolve_mlx_repo

    cfg = _backend_config()
    return create_backend(
        {
            "backend": cfg.backend,
            "language": language or chosen_language() or "auto",
            "model_repo": resolve_mlx_repo(cfg.model),
            "whisper_cpp_binary": cfg.whisper_cpp_binary,
            "whisper_cpp_model_path": cfg.whisper_cpp_model_path,
            "whisper_cpp_threads": cfg.whisper_cpp_threads,
        }
    )


async def transcribe_async(session_dir: Path, language: str, progress: TranscriptionProgress | None = None) -> str:
    from oncue.modules.transcriber.postcall import transcribe_session

    spoken = await asyncio.to_thread(recording_language, session_dir, build_backend)
    backend = build_backend(spoken)
    try:
        body = await transcribe_session(
            session_dir,
            backend,
            label_map=NOTETAKER_LABELS.get(language, NOTETAKER_LABELS["en"]),
            markers=session_markers(session_dir),
            marker_label=HEADER_TEXT.get(language, HEADER_TEXT["en"])["marker"],
            notes=session_tap_notes(session_dir, language),
            progress=progress,
        )
        # One line per session, also when whisper.cpp fell back to mlx-whisper:
        # afterwards you can tell which backend actually wrote the transcript.
        logger.info("Transcribed session %s with %s", session_dir.name, type(backend).__name__)
    finally:
        await backend.stop()
    # The stop is the last event of the recording, so its line closes the transcript.
    return body + auto_stop_line(session_dir, language)


def transcribe_session_dir(session_dir: Path, progress: TranscriptionProgress | None = None) -> Path:
    """Transcribe one session (blocking) and write transcript.md atomically."""
    if not list(session_dir.glob("*.wav")):
        raise RuntimeError(msg("no_recording"))
    lang = nt_i18n.language()
    body = asyncio.run(transcribe_async(session_dir, lang, progress))
    target = session_dir / TRANSCRIPT_NAME
    tmp = target.with_name(target.name + ".tmp")
    tmp.write_text(render_transcript_md(session_dir, body, lang), encoding="utf-8")
    os.replace(tmp, target)
    return target


def keep_audio() -> bool:
    """``NOTETAKER_KEEP_AUDIO`` from the environment or ``.env`` (default true).

    An unreadable value is logged and treated as the default ``true``: audio is
    only ever deleted on an explicit, valid ``false``.
    """
    from oncue.core.config import NotetakerConfig, load_env

    load_env()
    try:
        return NotetakerConfig.from_env().keep_audio
    except ValueError as exc:
        logger.error("Invalid NOTETAKER_KEEP_AUDIO (%s); keeping the notetaker audio", exc)
        return True


def record_audio_removed(session_dir: Path, removed_names: list[str]) -> None:
    """One audit line per removal run (file names only, never content).

    Non-blocking: a failing audit write is logged and does not undo or block the
    deletion, exactly like the registered-session purge.
    """
    try:
        get_audit_writer().write(
            {
                "ts": _dt.datetime.now(_dt.UTC).isoformat(),
                "session_id": session_dir.name,
                "event_type": "audio_removed",
                "files": removed_names,
            }
        )
    except Exception as exc:
        logger.error("Notetaker audio-removal audit write failed (non-blocking): %s", exc)


def remove_notetaker_audio(session_dir: Path) -> bool:
    """Delete the two WAV tracks and record the removal in ``metadata.json``.

    Only runs after ``transcript.md`` has been written. A session that is still
    recording or waiting for transcription keeps its audio: the caller clears
    the pending marker first, and this function refuses a folder that still
    carries either marker or has no ``transcript.md``. Each actual WAV deletion
    also leaves one ``audio_removed`` line in the audit trail before the early
    return and before the metadata is persisted: a partial removal still records
    exactly the files that are really gone. Returns ``True`` only when both WAVs
    are gone *and* the removal was persisted; a failed read or unlink leaves the
    claim out of metadata and is logged, so it never looks successful from the
    library.
    """
    for marker in (RECORDING_MARKER, PENDING_MARKER):
        if (session_dir / marker).exists():
            logger.info("Notetaker audio kept for %s: %s still present", session_dir.name, marker)
            return False
    if not (session_dir / TRANSCRIPT_NAME).is_file():
        logger.error("Notetaker audio kept for %s: transcript.md is missing", session_dir.name)
        return False
    # Read metadata before deleting anything: a corrupt file means the removal
    # could not be recorded, so the audio stays rather than disappearing unrecorded.
    metadata_path = session_dir / "metadata.json"
    metadata = read_json(metadata_path)
    if metadata is None:
        if metadata_path.exists():
            logger.error("Refusing to overwrite unreadable %s; audio removal not recorded", metadata_path)
            return False
        metadata = {"session_id": session_dir.name}
    remaining: list[Path] = []
    removed_names: list[str] = []
    for label in NOTETAKER_AUDIO_LABELS:
        wav = session_dir / f"{label}.wav"
        existed = wav.exists()
        try:
            wav.unlink(missing_ok=True)
        except OSError as exc:
            logger.error("Could not remove %s: %s", wav, exc)
            remaining.append(wav)
            continue
        if existed:
            removed_names.append(wav.name)
    # Record the deletion itself before the early return and before the metadata
    # write: a partial removal still leaves the files that are really gone in the
    # trail, and if persisting the metadata fails later the audio is still gone.
    if removed_names:
        record_audio_removed(session_dir, removed_names)
    if remaining:
        return False
    metadata["audio_removed"] = True
    metadata["audio_removed_at"] = _dt.datetime.now(_dt.UTC).isoformat()
    tmp = metadata_path.with_name(metadata_path.name + ".tmp")
    try:
        tmp.write_text(json.dumps(metadata, indent=2), encoding="utf-8")
        tmp.chmod(0o600)
        os.replace(tmp, metadata_path)
    except OSError as exc:
        logger.error("Could not record audio removal in %s: %s", metadata_path, exc)
        return False
    logger.info("Notetaker audio removed after transcription: %s", session_dir.name)
    return True
