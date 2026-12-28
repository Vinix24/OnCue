"""Recording folder endpoints, using the library's injected local-access guard."""

from collections.abc import Callable
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from oncue.core import recording_folders as folders
from oncue.core.recording_library import InvalidRecordingIdError, RecordingNotFoundError


@contextmanager
def folder_errors():
    """Map storage failures for folder routes and the library's folder reads."""
    try:
        yield
    except (folders.InvalidFolderError, InvalidRecordingIdError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except (folders.FolderNotFoundError, RecordingNotFoundError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except folders.DuplicateFolderError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except (folders.FolderStorageError, OSError) as exc:
        raise HTTPException(status_code=500, detail="recording folder storage unavailable") from exc


async def _field(request: Request, key: str) -> Any:
    try:
        body = await request.json()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="invalid JSON request") from exc
    if not isinstance(body, dict) or set(body) != {key}:
        raise HTTPException(status_code=400, detail=f"request must contain only {key}")
    return body[key]


def build_folders_router(guard: Callable[[Request], None], sessions_dir: Callable[[], Path]) -> APIRouter:
    router = APIRouter()

    @router.get("/api/folders")
    def list_folders(request: Request) -> JSONResponse:
        guard(request)
        with folder_errors():
            return JSONResponse({"folders": folders.list_folders(sessions_dir().resolve())})

    @router.post("/api/folders", status_code=201)
    async def create_folder(request: Request) -> JSONResponse:
        guard(request)
        name = await _field(request, "name")
        with folder_errors():
            return JSONResponse(folders.create_folder(sessions_dir().resolve(), name), status_code=201)

    @router.patch("/api/folders/{folder_id}")
    async def rename_folder(request: Request, folder_id: str) -> JSONResponse:
        guard(request)
        name = await _field(request, "name")
        with folder_errors():
            return JSONResponse(folders.rename_folder(sessions_dir().resolve(), folder_id, name))

    @router.delete("/api/folders/{folder_id}")
    def delete_folder(request: Request, folder_id: str) -> JSONResponse:
        guard(request)
        with folder_errors():
            folders.delete_folder(sessions_dir().resolve(), folder_id)
        return JSONResponse({"ok": True})

    @router.put("/api/sessions/{session_id}/folder")
    async def assign_session(request: Request, session_id: str) -> JSONResponse:
        guard(request)
        folder_id = await _field(request, "folder_id")
        with folder_errors():
            folders.assign_session(sessions_dir().resolve(), session_id, folder_id)
        return JSONResponse({"id": session_id, "folder_id": folder_id})

    return router
