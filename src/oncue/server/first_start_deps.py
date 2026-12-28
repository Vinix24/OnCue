"""The first-start wizard's dependencies for the one server (plan 2.5).

The wizard's routes live in ``notetaker.first_start_api``; this module builds the real
``FirstStartDeps`` from the one server's own objects: its port, its model downloader,
its broadcast and the notetaker's transcription backend.
"""

from __future__ import annotations

import asyncio
import logging
import sys
import threading
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from oncue.core import first_start
from oncue.core.audit_ledger import get_audit_writer
from oncue.notetaker import first_start_api as nt_first_start
from oncue.notetaker.transcription import build_backend

logger = logging.getLogger("oncue.server")


def model_state(downloader: Any) -> str:
    """``ready``, ``downloading`` or ``failed``; an unknown state fails closed.

    ``None`` means this server manages no download (started from source): there is nothing to wait for.
    """
    if downloader is None:
        return "ready"
    state = str(downloader.status().get("state") or "")
    if state in {"ready", "failed"}:
        return state
    if state in {"missing", "downloading", "preparing"}:
        return "downloading"
    logger.warning("Unknown speech-model state %r during the voice test", state)
    return "failed"


def tap_probe() -> dict:
    """A short system-audio tap, next to the microphone prompt; non-macOS skips it."""
    if sys.platform != "darwin":
        return {"status": "skipped"}
    from oncue.wizard import detectors

    # Silence during the voice test is not a denial: only stderr permission words fail it.
    status = detectors.probe_system_audio()["status"]
    return {"granted": {"status": "ok"}, "denied": {"status": "failed", "settings": "system_audio"}}.get(
        status, {"status": "unknown"}
    )


def transcribe_sample(path: Path) -> str:
    """Transcribe the sample with the notetaker's own backend."""
    backend = build_backend()

    async def _run() -> list[dict]:
        try:
            return await backend.transcribe_file_segments(path)
        finally:
            await backend.stop()

    words = [str(segment.get("text") or "").strip() for segment in asyncio.run(_run())]
    return " ".join(word for word in words if word).strip()


def record_mic_sample(
    path: Path,
    loop: asyncio.AbstractEventLoop,
    broadcast: Callable[[dict], Awaitable[None]],
    duration_seconds: float = nt_first_start.VOICE_TEST_SECONDS,
) -> dict:
    """Record the default mic to a mono 16 kHz WAV; raises audio errors to the caller."""
    import wave

    import numpy as np

    from oncue.audio.capture import AudioConfig, MicStream
    from oncue.audio.levels import rms_dbfs

    def emit(dbfs: float) -> None:
        """One live level for the card; a dead client never stops the test."""
        try:
            asyncio.run_coroutine_threadsafe(broadcast({"type": "voice_level", "db": round(float(dbfs), 1)}), loop)
        except RuntimeError as exc:  # event loop closed while the test ran
            logger.info("Could not publish the voice level: %s", exc)

    path.parent.mkdir(parents=True, exist_ok=True)
    levels: list[float] = []
    stream = MicStream(
        AudioConfig(sample_rate=16000, channels=1, dtype="float32", chunk_size=1024, capture_method="mic")
    )
    stream.start()
    try:
        deadline = time.monotonic() + duration_seconds
        with wave.open(str(path), "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(16000)
            while time.monotonic() < deadline:
                frame = stream.read()
                if frame is None:
                    time.sleep(0.02)
                    continue
                samples = np.asarray(frame, dtype=np.float32).reshape(-1)
                if samples.size == 0:
                    continue
                level = float(rms_dbfs(samples))
                levels.append(level)
                emit(level)
                wav.writeframes((np.clip(samples, -1.0, 1.0) * 32767.0).astype("<i2").tobytes())
    except BaseException:
        # A failure mid-recording leaves a partial sample of the user's voice: remove it on every failure.
        nt_first_start.discard_voice_sample(path)
        raise
    finally:
        stream.stop()
    try:
        path.chmod(0o600)  # the user's voice is owner-only
    except OSError as exc:
        logger.warning("Could not restrict the voice sample %s: %s", path, exc)
    return {"peak_db": max(levels, default=-120.0), "mean_db": sum(levels) / len(levels) if levels else -120.0}


def build_first_start_deps(
    *, port: int, model_downloader: Any, broadcast: Callable[[dict], Awaitable[None]]
) -> nt_first_start.FirstStartDeps:
    """One voice sample per server: the record and transcribe routes share ``voice`` under ``voice_lock``.

    The helpers are looked up at call time, so a test replaces the microphone by patching this module.
    """
    return nt_first_start.FirstStartDeps(
        state_path=lambda: first_start.default_path(),
        port=lambda: port,
        audit_writer=lambda: get_audit_writer(),
        record_mic_sample=lambda path, loop: record_mic_sample(path, loop, broadcast),
        tap_probe=lambda: tap_probe(),
        model_state=lambda: model_state(model_downloader),
        transcribe_sample=lambda path: transcribe_sample(path),
        voice={"recording": False, "path": None, "peak_db": None, "mean_db": None},
        voice_lock=threading.Lock(),
    )
