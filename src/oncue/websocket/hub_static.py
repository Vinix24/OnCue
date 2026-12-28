"""Static asset mounting for the hub app."""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from oncue.core import i18n
from oncue.core.paths import resolve_app_resource


def mount_static_apps(app: FastAPI, *, project_root: Path | None = None) -> None:
    if project_root is not None:
        root = project_root
    else:
        root = resolve_app_resource(".")
    dashboard_dir = root / "dashboard"
    presentation_dir = root / "presentation"

    supported = i18n.supported_languages()

    @app.get("/dashboard/i18n/{language}.json")
    def catalog(language: str) -> FileResponse:
        if language not in supported:
            raise HTTPException(status_code=404)
        return FileResponse(dashboard_dir / "i18n" / f"{language}.json")

    if dashboard_dir.is_dir():
        app.mount("/dashboard", StaticFiles(directory=str(dashboard_dir), html=True), name="dashboard")
    if presentation_dir.is_dir():
        app.mount("/presentation", StaticFiles(directory=str(presentation_dir), html=True), name="presentation")
