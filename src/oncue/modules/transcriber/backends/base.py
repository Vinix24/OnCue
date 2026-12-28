from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Protocol

import numpy as np


class NoSpeechError(RuntimeError):
    """A decode succeeded but produced no speech segments; the track may be silent.

    Distinct from a plain ``RuntimeError`` so a multi-track caller can skip one
    silent track instead of failing the whole session. A failed decode, a
    non-zero exit, an API error or a malformed response stays a plain
    ``RuntimeError``; only a valid-but-empty segment list raises this.
    """


class TranscriptionBackend(Protocol):
    async def start(self, stop_event: asyncio.Event) -> None: ...

    async def warmup(self) -> None: ...

    async def transcribe(self, audio: np.ndarray) -> str: ...

    async def transcribe_file(self, path: Path) -> str: ...

    async def transcribe_file_segments(self, path: Path) -> list[dict]: ...

    async def stop(self) -> None: ...
