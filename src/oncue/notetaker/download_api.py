"""Local-only downloads of stored recordings, using the shared library readers."""

import logging
import re
import shutil
import tempfile
import unicodedata
from collections.abc import Callable
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, Response
from starlette.background import BackgroundTask

from oncue.core import recording_library as lib
from oncue.core import recording_summaries as summaries
from oncue.core.docx_writer import DOCX_MEDIA_TYPE, Block, build_docx
from oncue.core.i18n import t as translate
from oncue.notetaker import audio_export

logger = logging.getLogger(__name__)


def _summary_blocks(fields: dict) -> list[Block]:
    if (any(not isinstance(fields[key], str) for key in lib.SUMMARY_TEXT_KEYS)
            or any(not isinstance(fields[key], list) or not all(isinstance(item, str) for item in fields[key])
                   for key in lib.SUMMARY_LIST_KEYS)):
        raise HTTPException(status_code=500, detail="stored summary has invalid fields")
    blocks: list[Block] = []
    for level, heading, key in (("h1", "Summary", "short_summary"), ("h2", "Overview", "overview"),
                                ("h2", "Keywords", "keywords"), ("h2", "Action items", "action_items"),
                                ("h2", "Open questions", "open_questions")):
        value = fields[key]
        if value:
            blocks.append((level, heading))
            if isinstance(value, list):
                blocks.extend(("li", item) for item in value)
            else:
                blocks.append(("p", str(value)))
    return blocks


def _form_blocks(session: Path, form: str) -> list[Block]:
    """A stored summary form: the form's English name, then one section per non-empty field."""
    fields = summaries.read_summary(session, form)["fields"]
    blocks: list[Block] = [("h1", translate("library." + summaries.form_label_key(form), lang="en"))]
    for name in summaries.form_fields(form):
        value = fields[name]
        if isinstance(value, list):
            items = [("li", item) for item in value]
        else:
            text = str(value).strip()
            items = [("p", text)] if text else []
        if items:
            blocks.append(("h2", name.replace("_", " ").capitalize()))
            blocks.extend(items)
    return blocks


_BLOCK_MARKER = re.compile(r"^(?:[#\-*+>]|\d+\.)")
_DIGIT_MARKER = re.compile(r"^(\d+)\.")


def _escape_marker(text: str) -> str:
    """Escape a paragraph that would read as a block marker: the period after digits, a backslash before the rest."""
    if not _BLOCK_MARKER.match(text):
        return text
    return _DIGIT_MARKER.sub(r"\1\\.", text, count=1) if text[0].isdigit() else "\\" + text


def _file_stem(row: dict, session_id: str) -> str:
    title = unicodedata.normalize("NFKD", row["title"]).encode("ascii", "ignore").decode("ascii")
    title = re.sub(r"[^A-Za-z0-9_-]+", "-", title)[:120].strip("-_")
    return f"{row['date']}-{title}" if title else session_id


def _transcript_blocks(row: dict, body: str) -> list[Block]:
    title = " ".join(str(row["title"]).split())
    blocks: list[Block] = [("h1", title), ("p", str(row["date"]))]
    blocks.extend(("p", line.strip()) for line in body.splitlines() if line.strip())
    return blocks


def render_markdown(blocks: list[Block], *, escape_markers: bool = False) -> str:
    """Blocks as Markdown: bullets follow each other on single lines, other blocks are set apart by a blank line."""
    out: list[str] = []
    previous = ""
    for kind, text in blocks:
        if kind in {"h1", "h2"}:
            line = ("# " if kind == "h1" else "## ") + text
        elif kind == "li":
            line = f"- {text}"
        else:
            line = _escape_marker(text) if escape_markers else text
        out.append(("\n" if kind == "li" and previous == "li" else "\n\n" if out else "") + line)
        previous = kind
    return "".join(out) + "\n"


def build_download_router(guard: Callable[[Request], None], sessions_dir: Callable[[], Path]) -> APIRouter:
    router = APIRouter()

    def download(request: Request, session_id: str, *, summary: bool, fmt: str, form: str | None = None) -> Response:
        guard(request)
        base = sessions_dir().resolve()
        session = lib.resolve_session_dir(session_id, base)
        if session is None:
            raise HTTPException(status_code=404, detail="recording not found")
        body = ""
        blocks: list[Block] = []
        try:
            if lib.is_busy(session):
                raise HTTPException(status_code=409, detail="recording is still in progress")
            report = lib.report_for(session_id, lib.reports_index(base))
            row = lib.session_summary(session, report)
            if row is None:
                raise HTTPException(status_code=404, detail="recording not found")
            if summary and form is not None:
                blocks = _form_blocks(session, form)
            elif summary:
                fields = lib.summary_fields(report)
                if fields is None:
                    raise HTTPException(status_code=404, detail="summary not found")
                blocks = _summary_blocks(fields)
            else:
                body, _ = lib.read_transcript(session, truncate=False)
                if body is None or not body.strip():
                    raise HTTPException(status_code=404, detail="transcript not found")
                if fmt != "txt":
                    blocks = _transcript_blocks(row, body)
        except summaries.UnknownSummaryFormError as exc:
            raise HTTPException(status_code=404, detail="unknown_form") from exc
        except summaries.SummaryNotFoundError as exc:
            raise HTTPException(status_code=404, detail="summary not found") from exc
        except summaries.SummaryCorruptError as exc:
            raise HTTPException(status_code=409, detail="summary_corrupt") from exc
        except (FileNotFoundError, lib.RecordingLibraryError) as exc:
            raise HTTPException(status_code=404, detail="recording content not found") from exc
        except (OSError, UnicodeError) as exc:
            raise HTTPException(status_code=500, detail="recording content could not be read") from exc

        stem = _file_stem(row, session_id)
        name = ("summary" if form is None else f"summary-{form}") if summary else "transcript"
        headers = {"Content-Disposition": f'attachment; filename="{stem}-{name}.{fmt}"', "Cache-Control": "no-store"}
        if fmt == "docx":
            return Response(build_docx(blocks), media_type=DOCX_MEDIA_TYPE, headers=headers)
        if fmt == "md":
            body = render_markdown(blocks, escape_markers=not summary)
        return Response(body, media_type="text/plain" if fmt == "txt" else "text/markdown", headers=headers)

    @router.get("/api/sessions/{session_id}/audio")
    def audio(request: Request, session_id: str) -> Response:
        guard(request)
        base = sessions_dir().resolve()
        session = lib.resolve_session_dir(session_id, base)
        if session is None:
            raise HTTPException(status_code=404, detail="recording not found")
        if lib.is_busy(session):
            raise HTTPException(status_code=409, detail="recording is still in progress")
        row = lib.session_summary(session, lib.report_for(session_id, lib.reports_index(base)))
        if row is None:
            raise HTTPException(status_code=404, detail="recording not found")
        tracks = [path for label in lib.NOTETAKER_AUDIO_LABELS
                  if (path := session / f"{label}.wav").is_file() and not path.is_symlink()]
        if not tracks or lib.audio_removed(session, lib.read_metadata(session)):
            raise HTTPException(status_code=404, detail="audio_removed")
        work = Path(tempfile.mkdtemp(prefix="oncue-audio-"))  # owner-only, outside the session folder
        try:
            mixed = work / "mix.wav"
            audio_export.mix_tracks(tracks, mixed)
            m4a = work / "mix.m4a"
            ext, source, media = ("m4a", m4a, "audio/mp4") if audio_export.to_m4a(mixed, m4a, session_id) \
                else ("wav", mixed, "audio/wav")
            headers = {"Content-Disposition": f'attachment; filename="{_file_stem(row, session_id)}-audio.{ext}"',
                       "Cache-Control": "no-store"}
            return FileResponse(source, media_type=media, headers=headers,
                                background=BackgroundTask(shutil.rmtree, work, ignore_errors=True))
        except audio_export.AudioExportError as exc:
            logger.warning("audio export %s: %s", session_id, exc)
            shutil.rmtree(work, ignore_errors=True)
            raise HTTPException(status_code=500, detail="audio could not be read") from exc
        except BaseException:
            shutil.rmtree(work, ignore_errors=True)
            raise

    @router.get("/api/sessions/{session_id}/transcript.txt")
    def transcript(request: Request, session_id: str) -> Response:
        return download(request, session_id, summary=False, fmt="txt")

    @router.get("/api/sessions/{session_id}/transcript.md")
    def transcript_md(request: Request, session_id: str) -> Response:
        return download(request, session_id, summary=False, fmt="md")

    @router.get("/api/sessions/{session_id}/transcript.docx")
    def transcript_docx(request: Request, session_id: str) -> Response:
        return download(request, session_id, summary=False, fmt="docx")

    @router.get("/api/sessions/{session_id}/summary.md")
    def summary(request: Request, session_id: str, form: str | None = None) -> Response:
        return download(request, session_id, summary=True, fmt="md", form=form)

    @router.get("/api/sessions/{session_id}/summary.docx")
    def summary_docx(request: Request, session_id: str, form: str | None = None) -> Response:
        return download(request, session_id, summary=True, fmt="docx", form=form)

    return router
