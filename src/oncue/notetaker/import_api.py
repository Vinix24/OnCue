"""Local-only import of a WAV recording made elsewhere (``POST /api/library/import``)."""

from __future__ import annotations

import asyncio
import logging
import os
import secrets
import shutil
from collections.abc import Callable
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from oncue.core import audio_convert as conv
from oncue.core import recording_import as imp
from oncue.core.config import import_convert_timeout_s, import_max_bytes, transcript_import_max_bytes
from oncue.core.recording_library import RecordingLibraryError
from oncue.core.transcript_import import TranscriptImportError, create_transcript_session

logger = logging.getLogger("oncue.record_server")

ACCEPTED_CONTENT_TYPES = frozenset({
    "application/octet-stream", "audio/wav", "audio/x-wav", "audio/wave",
    "audio/mpeg", "audio/mp4", "audio/x-m4a", "audio/aac",
})
TRANSCRIPT_CONTENT_TYPES = frozenset({
    "application/json", "text/markdown", "text/plain", "application/octet-stream",
})
CONVERT_STATUS = {conv.NEEDS_MAC: 415, conv.UNDECODABLE: 415, conv.CONVERSION_TIMEOUT: 504}
Enqueue = Callable[[Path, asyncio.AbstractEventLoop | None], None]


def build_import_router(
    guard: Callable[[Request], None], sessions_dir: Callable[[], Path], enqueue: Enqueue | None
) -> APIRouter:
    router = APIRouter()

    @router.post("/api/library/import")
    async def import_recording(request: Request, name: str = "") -> JSONResponse:
        guard(request)
        if request.headers.get("content-type", "").split(";")[0].strip().lower() not in ACCEPTED_CONTENT_TYPES:
            raise HTTPException(
                status_code=415, detail="send the file as audio/wav, audio/mpeg, audio/mp4, audio/x-m4a, audio/aac "
                "or application/octet-stream")
        try:
            imp.title_from_name(name)
        except imp.InvalidImportNameError as exc:
            raise HTTPException(status_code=400, detail="missing or unsafe file name") from exc
        if enqueue is None:
            raise HTTPException(status_code=503, detail="transcription is not available")
        max_bytes = import_max_bytes()  # an invalid setting raises: a visible 500, never an unlimited cap
        declared = request.headers.get("content-length", "")
        if declared.isdigit() and int(declared) > max_bytes:
            raise HTTPException(status_code=413, detail="file is over the import size cap")

        base = sessions_dir().resolve()
        base.mkdir(parents=True, exist_ok=True)  # fresh install: same creation the recorder does
        token = secrets.token_hex(8)
        part = base / f".import-{token}.part"
        converted = base / f".import-{token}.converted.part"
        try:
            received = 0
            # owner-only from creation: a reader that opens it now keeps access after any later chmod
            with os.fdopen(os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as out:
                async for chunk in request.stream():
                    received += len(chunk)
                    if received > max_bytes:
                        raise HTTPException(status_code=413, detail="file is over the import size cap")
                    out.write(chunk)
            audio = part
            if conv.sniff_format(part) in ("mp3", "m4a"):
                timeout_s = import_convert_timeout_s()
                await asyncio.to_thread(conv.convert_to_import_wav, part, converted, timeout_s)
                audio = converted
            session = imp.create_import_session(audio, base, name)
            try:
                enqueue(session, asyncio.get_running_loop())
            except BaseException:
                shutil.rmtree(session)
                raise
        except conv.AudioConvertError as exc:
            logger.warning("Import conversion failed: %s", exc.reason)
            raise HTTPException(status_code=CONVERT_STATUS[exc.reason], detail=exc.reason) from exc
        except imp.InvalidWavError as exc:
            raise HTTPException(status_code=415, detail=str(exc)) from exc
        except (RecordingLibraryError, OSError) as exc:
            logger.warning("Import failed: %s", exc)
            raise HTTPException(status_code=500, detail="the recording could not be imported") from exc
        finally:
            part.unlink(missing_ok=True)
            converted.unlink(missing_ok=True)
        return JSONResponse({"session_id": session.name}, status_code=201)

    @router.post("/api/library/import/transcript")
    async def import_transcript(request: Request, name: str = "") -> JSONResponse:
        guard(request)
        if request.headers.get("content-type", "").split(";")[0].strip().lower() not in TRANSCRIPT_CONTENT_TYPES:
            raise HTTPException(
                status_code=415, detail="send the file as application/json, text/markdown, text/plain "
                "or application/octet-stream")
        try:
            imp.title_from_name(name)
        except imp.InvalidImportNameError as exc:
            raise HTTPException(status_code=400, detail="missing or unsafe file name") from exc
        max_bytes = transcript_import_max_bytes()  # an invalid setting raises: a visible 500, never an unlimited cap
        declared = request.headers.get("content-length", "")
        if declared.isdigit() and int(declared) > max_bytes:
            raise HTTPException(status_code=413, detail="file is over the import size cap")
        content = bytearray()
        async for chunk in request.stream():
            content += chunk
            if len(content) > max_bytes:
                raise HTTPException(status_code=413, detail="file is over the import size cap")
        base = sessions_dir().resolve()
        try:
            session = create_transcript_session(bytes(content), base, name)
        except TranscriptImportError as exc:
            raise HTTPException(status_code=400, detail=exc.reason) from exc
        except (RecordingLibraryError, OSError) as exc:
            logger.warning("Transcript import failed: %s", exc)
            raise HTTPException(status_code=500, detail="the transcript could not be imported") from exc
        return JSONResponse({"session_id": session.name}, status_code=201)

    return router
