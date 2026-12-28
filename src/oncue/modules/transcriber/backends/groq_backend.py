from __future__ import annotations

import asyncio
import io
import logging
import os
import wave
from pathlib import Path

import httpx
import numpy as np

from oncue.modules.transcriber.backends.base import NoSpeechError
from oncue.modules.transcriber.wav_utils import encode_wav_bytes

logger = logging.getLogger(__name__)

GROQ_WHISPER_MODEL = "whisper-large-v3-turbo"
GROQ_DEFAULT_BASE_URL = "https://api.groq.com/openai/v1"
# Groq rejects uploads above its file-size limit. Split a larger recording into
# frame-aligned WAV chunks and shift each chunk's timestamps by its offset.
GROQ_MAX_FILE_BYTES = 25 * 1024 * 1024
_WAV_HEADER_ALLOWANCE = 1024


class GroqBackend:
    """Cloud transcription via Groq's ``whisper-large-v3-turbo`` endpoint.

    CLOUD backend: every audio chunk leaves the machine as a WAV upload to
    Groq's API. Measured ~5x faster than the local whisper.cpp path at
    comparable NL transcription quality, but it is never the default —
    whisper.cpp stays the privacy-first default backend. Selecting this
    backend is an explicit opt-in (dashboard dropdown or
    ``WHISPER_BACKEND=groq``).
    """

    def __init__(
        self,
        *,
        api_key: str | None = None,
        model: str = GROQ_WHISPER_MODEL,
        base_url: str | None = None,
        language: str = "nl",
        timeout_s: float = 30.0,
        max_file_bytes: int = GROQ_MAX_FILE_BYTES,
    ) -> None:
        key = (api_key if api_key is not None else os.getenv("GROQ_API_KEY", "")).strip()
        if not key:
            raise ValueError(
                "Transcription backend 'groq' is selected but GROQ_API_KEY is empty. "
                "Set GROQ_API_KEY in your .env, or switch WHISPER_BACKEND to whisper.cpp."
            )
        self._api_key = key
        self._model = model
        resolved_base = (base_url or os.getenv("GROQ_BASE_URL", GROQ_DEFAULT_BASE_URL)).rstrip("/")
        self._url = f"{resolved_base}/audio/transcriptions"
        self._language = language
        self._timeout_s = timeout_s
        self._max_file_bytes = max_file_bytes
        self._client: httpx.AsyncClient | None = None

    async def start(self, _stop_event: asyncio.Event) -> None:
        self._client = httpx.AsyncClient(timeout=self._timeout_s)

    async def warmup(self) -> None:
        # Groq hosts the model remotely — nothing local to load or warm up.
        return None

    async def transcribe(self, audio: np.ndarray) -> str:
        return _payload_text(await self._post(encode_wav_bytes(audio, 16000)))

    async def transcribe_file(self, path: Path) -> str:
        """Transcribe one file; split it into chunks when it exceeds the upload limit."""
        target = Path(path)
        if target.stat().st_size <= self._max_file_bytes:
            return _payload_text(await self._post(target.read_bytes()))
        segments = await self.transcribe_file_segments(target)
        return " ".join(segment["text"] for segment in segments).strip()

    async def transcribe_file_segments(self, path: Path) -> list[dict]:
        """Batch-transcribe a file into timestamped segments (post-call path).

        Same contract as ``WhisperCppBackend.transcribe_file_segments``: returns
        ``[{"start", "end", "text"}]`` in seconds, ordered by start. Files above
        Groq's upload limit are split into frame-aligned WAV chunks and each
        chunk's timestamps are shifted by its offset, so the merged result stays
        monotonic. A plain ``RuntimeError`` signals an API failure, a malformed
        response (no ``segments`` list), or raw entries that are malformed (not
        an object, or a missing/non-numeric ``start``/``end``) with no usable
        segment. ``NoSpeechError`` covers silence: the raw ``segments`` list is
        empty, or every entry is well formed but empty (missing, non-string or
        blank ``text``). For a chunked file every chunk may contribute nothing,
        and ``NoSpeechError`` is raised only when no chunk yields a usable
        segment and no chunk was malformed.
        """
        self._require_api_key()
        target = Path(path)
        if target.stat().st_size <= self._max_file_bytes:
            payload = await self._post(target.read_bytes(), response_format="verbose_json")
            raw_segments = payload.get("segments")
            if not isinstance(raw_segments, list):
                raise RuntimeError(f"Groq returned a malformed response for {target}: no 'segments' list.")
            if not raw_segments:
                raise NoSpeechError(f"Groq returned no timestamped segments for {target}; the recording may be silent.")
            segments, has_malformed = _payload_segments(payload)
            if segments:
                return segments
            if has_malformed:
                raise RuntimeError(
                    f"Groq returned {len(raw_segments)} segment(s) for {target} but none was usable "
                    "(malformed segment data and no usable segment)."
                )
            raise NoSpeechError(
                f"Groq returned {len(raw_segments)} segment(s) for {target} but every entry was empty; "
                "the recording may be silent."
            )
        return await self._transcribe_chunked(target)

    async def _transcribe_chunked(self, path: Path) -> list[dict]:
        try:
            with wave.open(str(path), "rb") as wf:
                channels = wf.getnchannels()
                sample_width = wf.getsampwidth()
                sample_rate = wf.getframerate()
                total_frames = wf.getnframes()
                frames_per_chunk = _frames_per_chunk(channels, sample_width, self._max_file_bytes)
                merged: list[dict] = []
                offset_frames = 0
                while offset_frames < total_frames:
                    wf.setpos(offset_frames)
                    frames = wf.readframes(min(frames_per_chunk, total_frames - offset_frames))
                    if not frames:
                        break
                    chunk_frames = len(frames) // (channels * sample_width)
                    offset_s = offset_frames / sample_rate
                    payload = await self._post(
                        _encode_wav_bytes(channels, sample_width, sample_rate, frames),
                        response_format="verbose_json",
                    )
                    raw_chunk_segments = payload.get("segments")
                    if not isinstance(raw_chunk_segments, list):
                        raise RuntimeError(
                            f"Groq returned a malformed response for {path}: the chunk at "
                            f"{offset_s:.1f}s has no 'segments' list."
                        )
                    chunk_segments, has_malformed = _payload_segments(payload)
                    if not chunk_segments and has_malformed:
                        raise RuntimeError(
                            f"Groq returned {len(raw_chunk_segments)} segment(s) for {path} in the "
                            f"chunk at {offset_s:.1f}s but none was usable "
                            "(malformed segment data and no usable segment)."
                        )
                    for segment in chunk_segments:
                        merged.append(
                            {
                                "start": segment["start"] + offset_s,
                                "end": segment["end"] + offset_s,
                                "text": segment["text"],
                            }
                        )
                    offset_frames += chunk_frames
        except (wave.Error, EOFError) as exc:
            raise RuntimeError(
                f"Groq cannot split {path}: it is larger than {self._max_file_bytes} bytes "
                f"but is not a readable WAV file ({exc})."
            ) from exc

        merged.sort(key=lambda item: item["start"])
        if not merged:
            raise NoSpeechError(f"Groq returned no timestamped segments for {path}; the recording may be silent.")
        return merged

    def _require_api_key(self) -> None:
        if not self._api_key.strip():
            raise RuntimeError(
                "Groq transcription requires GROQ_API_KEY. Set it in .env or switch WHISPER_BACKEND to whisper.cpp."
            )

    async def stop(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def _post(self, wav_bytes: bytes, *, response_format: str = "json") -> dict:
        self._require_api_key()
        client = self._client
        owns_client = client is None
        if client is None:
            client = httpx.AsyncClient(timeout=self._timeout_s)
        try:
            response = await client.post(
                self._url,
                headers={"Authorization": f"Bearer {self._api_key}"},
                files={"file": ("chunk.wav", wav_bytes, "audio/wav")},
                data={
                    "model": self._model,
                    **({} if self._language == "auto" else {"language": self._language}),
                    "response_format": response_format,
                },
            )
            response.raise_for_status()
        except httpx.HTTPError as exc:
            logger.warning("Groq transcription request failed: %s", exc)
            raise RuntimeError(f"Groq transcription request failed: {exc}") from exc
        finally:
            if owns_client:
                await client.aclose()

        payload = response.json()
        if not isinstance(payload, dict):
            raise RuntimeError(f"Groq transcription returned a non-object JSON payload: {payload!r}")
        return payload


def _payload_text(payload: dict) -> str:
    text = payload.get("text", "")
    return text.strip() if isinstance(text, str) else ""


def _payload_segments(payload: dict) -> tuple[list[dict], bool]:
    """Normalise Groq's ``verbose_json`` segments into ``[{start, end, text}]``.

    Returns ``(segments, has_malformed)``. An entry is malformed when it is not
    a dict, or its ``start``/``end`` is missing or not a number. An entry is
    empty — not malformed — when it is well formed but its ``text`` is missing,
    not a string, or blank after stripping. Usable segments are returned in
    start order; malformed and empty entries are skipped.
    """
    raw = payload.get("segments")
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


def _is_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _frames_per_chunk(channels: int, sample_width: int, max_file_bytes: int) -> int:
    frame_bytes = max(1, channels * sample_width)
    budget = max(frame_bytes, max_file_bytes - _WAV_HEADER_ALLOWANCE)
    return max(1, budget // frame_bytes)


def _encode_wav_bytes(channels: int, sample_width: int, sample_rate: int, frames: bytes) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(sample_width)
        wf.setframerate(sample_rate)
        wf.writeframes(frames)
    return buffer.getvalue()
