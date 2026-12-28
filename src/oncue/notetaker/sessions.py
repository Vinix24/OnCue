"""Session folder helpers: transcript rendering, markers and notes (moved from scripts/record_server.py)."""

from __future__ import annotations

import json
import logging
from pathlib import Path

from oncue.core.recording_library import PENDING_MARKER, session_started_at
from oncue.notetaker.i18n import HEADER_TEXT

logger = logging.getLogger("oncue.record_server")


def one_line_reason(exc: BaseException) -> str:
    text = str(exc).strip().splitlines()
    detail = text[0] if text else ""
    reason = f"{type(exc).__name__}: {detail}" if detail else type(exc).__name__
    return reason if len(reason) <= 200 else reason[:197] + "..."


def session_header_facts(session_dir: Path) -> tuple[str | None, str | None, int | None]:
    """(date, start time, duration seconds) of a session. Missing parts are None."""
    date_s: str | None = None
    start_s: str | None = None
    try:
        started = session_started_at(session_dir)
        date_s = started.strftime("%Y-%m-%d")
        start_s = started.strftime("%H:%M")
    except OSError as exc:
        logger.warning("Session dir %s has no start time; header has no date: %s", session_dir.name, exc)
    duration_s: int | None = None
    metadata_path = session_dir / "metadata.json"
    try:
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        duration_s = int(round(float(metadata["duration_ms"]) / 1000))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        logger.warning("No usable duration in %s: %s", metadata_path, exc)
    return date_s, start_s, duration_s


def fmt_duration(seconds: int) -> str:
    return f"{seconds // 60:02d}:{seconds % 60:02d}"


def render_transcript_md(session_dir: Path, body: str, language: str) -> str:
    text = HEADER_TEXT.get(language, HEADER_TEXT["en"])
    date_s, start_s, duration_s = session_header_facts(session_dir)
    lines = [f"# {text['title']}", ""]
    if date_s:
        lines.append(f"{text['date']}: {date_s}")
    if start_s:
        lines.append(f"{text['start']}: {start_s}")
    if duration_s is not None:
        lines.append(f"{text['duration']}: {fmt_duration(duration_s)}")
    lines.append("")
    lines.append(body.rstrip("\n") if body.strip() else text["empty"])
    return "\n".join(lines) + "\n"


def session_markers(session_dir: Path) -> list[float]:
    """Marker times in seconds of recording time; none when the session has none."""
    try:
        metadata = json.loads((session_dir / "metadata.json").read_text(encoding="utf-8"))
        return [float(m["offset_ms"]) / 1000 for m in metadata.get("markers") or []]
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        logger.info("No markers read from %s: %s", session_dir, exc)
        return []


def session_tap_notes(session_dir: Path, language: str) -> list[tuple[float, str]]:
    """``(seconds, text)`` for each lost and reattached tap event; other events add no line."""
    text = HEADER_TEXT.get(language, HEADER_TEXT["en"])
    try:
        metadata = json.loads((session_dir / "metadata.json").read_text(encoding="utf-8"))
        events = metadata.get("tap_events") or []
        return [
            (float(e["t"]), text["tap_lost" if e["event"] == "lost" else "tap_reattached"])
            for e in events
            if e["event"] in ("lost", "reattached")
        ]
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        logger.info("No tap events read from %s: %s", session_dir, exc)
        return []


def auto_stop_line(session_dir: Path, language: str) -> str:
    """The transcript line for a recording that silence stopped; empty when it was stopped by hand."""
    try:
        metadata = json.loads((session_dir / "metadata.json").read_text(encoding="utf-8"))
        stop = metadata.get("auto_stop")
        if not stop:
            return ""
        offset_s = float(stop["offset_ms"]) / 1000
        text = HEADER_TEXT.get(language, HEADER_TEXT["en"])["auto_stop"].format(seconds=int(stop["silence_s"]))
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        logger.info("No auto-stop marker read from %s: %s", session_dir, exc)
        return ""
    return f"[{int(offset_s) // 60:02d}:{int(offset_s) % 60:02d}] ({text})\n"


def write_marker(session_dir: Path, name: str = PENDING_MARKER) -> None:
    try:
        (session_dir / name).touch()
    except OSError as exc:
        logger.error("Could not write %s in %s: %s", name, session_dir, exc)


def write_note(path: Path, reason: str) -> None:
    try:
        path.write_text(reason + "\n", encoding="utf-8")
    except OSError as exc:
        logger.error("Could not write %s: %s", path, exc)


def clear_marker(session_dir: Path, name: str = PENDING_MARKER) -> None:
    try:
        (session_dir / name).unlink(missing_ok=True)
    except OSError as exc:
        logger.error("Could not remove %s in %s: %s", name, session_dir, exc)
