from __future__ import annotations

import asyncio
import inspect
import logging
import time
import wave
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from oncue.modules.transcriber.backends.base import NoSpeechError

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class MlxWhisperBackend:
    model_repo: str = "mlx-community/whisper-large-v3-turbo"
    language: str = "nl"
    adapter_path: str | None = None
    timeout_s: float = 30.0
    initial_prompt: str | None = None
    _resolved_adapter_path: str | None = field(init=False, default=None)
    _warned_unsupported_adapter: bool = field(init=False, default=False)

    def __post_init__(self) -> None:
        cleaned = (self.adapter_path or "").strip()
        if not cleaned:
            return

        candidate_path = Path(cleaned).expanduser()
        if candidate_path.exists():
            self._resolved_adapter_path = str(candidate_path)
            logger.info("Whisper adapter enabled: %s", self._resolved_adapter_path)
            return

        logger.warning(
            "WHISPER_FINE_TUNED_MODEL_PATH is set but does not exist (%s). Falling back to base model.",
            cleaned,
        )

    async def start(self, _stop_event: asyncio.Event) -> None:
        return None

    async def warmup(self) -> None:
        logger.info("Whisper model warmup starting...")
        started_at = time.perf_counter()
        await asyncio.to_thread(self._transcribe_sync, np.zeros(16000, dtype=np.float32))
        elapsed = time.perf_counter() - started_at
        logger.info("Whisper model ready (%.1fs)", elapsed)

    async def transcribe(self, audio: np.ndarray) -> str:
        return await self._bounded(asyncio.to_thread(self._transcribe_sync, audio))

    async def transcribe_file(self, path: Path) -> str:
        return await self._bounded(asyncio.to_thread(self._transcribe_file_sync, Path(path)))

    async def transcribe_file_segments(self, path: Path) -> list[dict]:
        """Batch-transcribe a file into timestamped segments (post-call path).

        Same contract as ``WhisperCppBackend.transcribe_file_segments``: returns
        ``[{"start", "end", "text"}]`` in seconds, ordered by start. A full call
        legitimately takes far longer than the per-chunk ``timeout_s``, so this
        run is unbounded. A plain ``RuntimeError`` is raised when the decode
        fails, the result is malformed (no ``segments`` list), or at least one
        raw entry is malformed (not an object, or a missing/non-numeric
        ``start``/``end``) and no usable segment results. ``NoSpeechError``
        covers silence: the raw ``segments`` list is empty, or every raw entry
        is well formed but empty (missing, non-string or blank ``text``), which
        is what whisper returns for a silent track. Malformed output therefore
        never becomes silence, but silence never fails the session either.
        """
        try:
            result = await asyncio.to_thread(self._transcribe_file_result_sync, Path(path))
        except Exception as exc:
            raise RuntimeError(f"mlx-whisper file transcription failed for {path}: {exc}") from exc
        if not isinstance(result, dict):
            raise RuntimeError(f"mlx-whisper returned a malformed result for {path}: expected an object.")
        raw_segments = result.get("segments")
        if not isinstance(raw_segments, list):
            raise RuntimeError(f"mlx-whisper returned a malformed result for {path}: no 'segments' list.")
        if not raw_segments:
            raise NoSpeechError(
                f"mlx-whisper returned no timestamped segments for {path}; the recording may be silent."
            )
        segments, has_malformed = _result_segments(result)
        if segments:
            return segments
        if has_malformed:
            raise RuntimeError(
                f"mlx-whisper returned {len(raw_segments)} segment(s) for {path} but none was usable "
                "(malformed segment data and no usable segment)."
            )
        raise NoSpeechError(
            f"mlx-whisper returned {len(raw_segments)} segment(s) for {path} but every entry was empty; "
            "the recording may be silent."
        )

    async def _bounded(self, coro: Any) -> str:
        """Bound a transcription coroutine so a wedged decode degrades to empty.

        Consistent with the whisper.cpp backend's subprocess timeout: a hung
        inference returns an empty transcript for that chunk instead of stalling
        the inference worker indefinitely.
        """
        try:
            return await asyncio.wait_for(coro, timeout=self.timeout_s)
        except TimeoutError:
            logger.warning(
                "mlx-whisper transcribe timed out after %.1fs — returning empty",
                self.timeout_s,
            )
            return ""

    def _transcribe_file_sync(self, path: Path) -> str:
        return _result_text(self._transcribe_file_result_sync(path))

    def _transcribe_file_result_sync(self, path: Path) -> Any:
        with wave.open(str(path), "rb") as wf:
            raw = wf.readframes(wf.getnframes())
        int16 = np.frombuffer(raw, dtype=np.int16)
        audio = int16.astype(np.float32) / 32768.0
        return self._transcribe_result_sync(audio)

    async def stop(self) -> None:
        return None

    def _transcribe_sync(self, audio: np.ndarray) -> str:
        return _result_text(self._transcribe_result_sync(audio))

    def _transcribe_result_sync(self, audio: np.ndarray) -> Any:
        import mlx_whisper

        kwargs: dict[str, Any] = {
            "path_or_hf_repo": self.model_repo,
            "language": None if self.language == "auto" else self.language,
            "condition_on_previous_text": False,
            "compression_ratio_threshold": 2.4,
            "no_speech_threshold": 0.6,
        }
        if self.initial_prompt:
            kwargs["initial_prompt"] = self.initial_prompt

        if self._resolved_adapter_path:
            adapter_kwarg = _find_adapter_kwarg(mlx_whisper.transcribe)
            if adapter_kwarg:
                kwargs[adapter_kwarg] = self._resolved_adapter_path
            elif not self._warned_unsupported_adapter:
                logger.warning(
                    "Adapter path configured (%s), but mlx_whisper.transcribe does not accept adapter kwargs.",
                    self._resolved_adapter_path,
                )
                self._warned_unsupported_adapter = True

        return mlx_whisper.transcribe(audio, **kwargs)


def _result_text(result: Any) -> str:
    if not isinstance(result, dict):
        return ""
    text = result.get("text", "")
    return text.strip() if isinstance(text, str) else ""


def _result_segments(result: Any) -> tuple[list[dict], bool]:
    """Normalise an mlx-whisper result into ``[{start, end, text}]`` in seconds.

    Returns ``(segments, has_malformed)``. An entry is malformed when it is not
    a dict, or its ``start``/``end`` is missing or not a number. An entry is
    empty — not malformed — when it is well formed but its ``text`` is missing,
    not a string, or blank after stripping. Usable segments are returned in
    start order; malformed and empty entries are skipped.
    """
    if not isinstance(result, dict):
        return [], False
    raw = result.get("segments")
    if not isinstance(raw, list):
        return [], False
    return _normalise_segments(raw)


def _normalise_segments(raw: list) -> tuple[list[dict], bool]:
    segments: list[dict] = []
    has_malformed = False
    for segment in raw:
        if not isinstance(segment, dict) or "start" not in segment or "end" not in segment:
            has_malformed = True
            continue
        start = segment["start"]
        end = segment["end"]
        if not _is_number(start) or not _is_number(end):
            has_malformed = True
            continue
        text = segment.get("text", "")
        if not isinstance(text, str) or not text.strip():
            continue
        segments.append({"start": float(start), "end": float(end), "text": text.strip()})
    segments.sort(key=lambda item: item["start"])
    return segments, has_malformed


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _find_adapter_kwarg(transcribe_fn: Any) -> str | None:
    try:
        signature = inspect.signature(transcribe_fn)
    except (TypeError, ValueError):
        return None

    for keyword in ("adapter_path", "lora_path", "adapter", "adapters_path"):
        if keyword in signature.parameters:
            return keyword

    for parameter in signature.parameters.values():
        if parameter.kind == inspect.Parameter.VAR_KEYWORD:
            return "adapter_path"
    return None
