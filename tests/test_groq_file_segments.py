"""``transcribe_file_segments`` for the Groq backend, with a fake HTTP layer.

No network and no real Groq API: ``httpx.AsyncClient`` is replaced, and the
uploaded bytes are parsed as WAV to prove chunk offsets stay monotonic.
"""

from __future__ import annotations

import asyncio
import io
import wave
from pathlib import Path

import httpx
import numpy as np
import pytest

from oncue.modules.transcriber.backends.base import NoSpeechError
from oncue.modules.transcriber.backends.groq_backend import GroqBackend
from oncue.modules.transcriber.postcall import transcribe_session


class _FakeResponse:
    def __init__(self, payload: dict) -> None:
        self._payload = payload

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict:
        return self._payload


class _FakeClient:
    def __init__(self, responder) -> None:
        self._responder = responder
        self.calls: list[dict] = []
        self.closed = False

    async def post(self, url: str, **kwargs) -> _FakeResponse:
        self.calls.append({"url": url, **kwargs})
        result = self._responder(kwargs)
        if isinstance(result, Exception):
            raise result
        return _FakeResponse(result)

    async def aclose(self) -> None:
        self.closed = True


def _patch_client(monkeypatch: pytest.MonkeyPatch, responder) -> _FakeClient:
    import oncue.modules.transcriber.backends.groq_backend as module

    client = _FakeClient(responder)
    monkeypatch.setattr(module.httpx, "AsyncClient", lambda **_kwargs: client)
    return client


def _tone_wav(path: Path, *, seconds: float = 1.0, rate: int = 16000) -> Path:
    samples = (0.1 * np.sin(2 * np.pi * 440 * np.arange(int(seconds * rate)) / rate)).astype(np.float32)
    pcm = (samples * 32767).astype(np.int16)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(pcm.tobytes())
    return path


def _chunk_responder(kwargs: dict) -> dict:
    data = kwargs["files"]["file"][1]
    with wave.open(io.BytesIO(data), "rb") as wf:
        frames = wf.getnframes()
        rate = wf.getframerate()
    return {"text": "chunk", "segments": [{"start": 0.0, "end": frames / rate, "text": "chunk"}]}


def test_single_upload_returns_ordered_segments_and_requests_verbose_json(tmp_path, monkeypatch):
    wav = _tone_wav(tmp_path / "call.wav", seconds=0.2)
    client = _patch_client(
        monkeypatch,
        lambda _kwargs: {
            "text": "",
            "segments": [
                {"start": 1.5, "end": 2.0, "text": " tweede "},
                {"start": 0.0, "end": 1.0, "text": " eerste "},
            ],
        },
    )
    backend = GroqBackend(api_key="gk-test", language="nl")

    segments = asyncio.run(backend.transcribe_file_segments(wav))

    assert segments == [
        {"start": 0.0, "end": 1.0, "text": "eerste"},
        {"start": 1.5, "end": 2.0, "text": "tweede"},
    ]
    assert len(client.calls) == 1
    assert client.calls[0]["data"]["response_format"] == "verbose_json"


def test_segments_render_the_same_notetaker_transcript_shape(tmp_path, monkeypatch):
    session = tmp_path / "20260101-120000"
    session.mkdir()
    _tone_wav(session / "prospect.wav", seconds=0.2)
    _patch_client(
        monkeypatch,
        lambda _kwargs: {
            "text": "",
            "segments": [
                {"start": 0.0, "end": 1.0, "text": " hallo "},
                {"start": 2.0, "end": 3.0, "text": " wereld "},
            ],
        },
    )
    backend = GroqBackend(api_key="gk-test", language="nl")

    transcript = asyncio.run(transcribe_session(session, backend))

    assert transcript.splitlines() == [
        "[00:00] PROSPECT: hallo",
        "[00:02] PROSPECT: wereld",
    ]


def test_large_file_is_chunked_and_timestamps_stay_monotonic(tmp_path, monkeypatch):
    wav = _tone_wav(tmp_path / "long.wav", seconds=1.0)
    client = _patch_client(monkeypatch, _chunk_responder)
    backend = GroqBackend(api_key="gk-test", max_file_bytes=6000)

    segments = asyncio.run(backend.transcribe_file_segments(wav))

    assert len(client.calls) > 2
    assert all(len(call["files"]["file"][1]) <= 6000 for call in client.calls)
    starts = [segment["start"] for segment in segments]
    assert starts == sorted(starts)
    assert len(set(starts)) == len(starts)
    assert starts[0] == pytest.approx(0.0)
    assert segments[-1]["end"] == pytest.approx(1.0, abs=0.01)


def test_missing_api_key_raises_a_clear_error(tmp_path, monkeypatch):
    wav = _tone_wav(tmp_path / "call.wav", seconds=0.1)
    _patch_client(monkeypatch, _chunk_responder)
    backend = GroqBackend(api_key="gk-test")
    backend._api_key = "   "  # noqa: SLF001 — simulate a key that went missing after construction

    with pytest.raises(RuntimeError, match="GROQ_API_KEY"):
        asyncio.run(backend.transcribe_file_segments(wav))


def test_empty_but_valid_segments_raise_no_speech_error(tmp_path, monkeypatch):
    wav = _tone_wav(tmp_path / "silent.wav", seconds=0.1)
    _patch_client(monkeypatch, lambda _kwargs: {"text": "", "segments": []})
    backend = GroqBackend(api_key="gk-test")

    with pytest.raises(NoSpeechError, match="no timestamped segments"):
        asyncio.run(backend.transcribe_file_segments(wav))


def test_missing_segments_field_is_a_plain_runtime_error(tmp_path, monkeypatch):
    wav = _tone_wav(tmp_path / "silent.wav", seconds=0.1)
    _patch_client(monkeypatch, lambda _kwargs: {"text": "hallo"})
    backend = GroqBackend(api_key="gk-test")

    with pytest.raises(RuntimeError, match="malformed response") as err:
        asyncio.run(backend.transcribe_file_segments(wav))
    assert not isinstance(err.value, NoSpeechError)


def test_single_upload_raw_segments_that_all_normalise_away_raise_a_plain_runtime_error(tmp_path, monkeypatch):
    wav = _tone_wav(tmp_path / "call.wav", seconds=0.2)
    _patch_client(
        monkeypatch,
        lambda _kwargs: {
            "text": "hallo",
            "segments": [
                {"start": "nope", "end": 1.0, "text": "hallo"},  # non-numeric start
                {"start": 0.0, "end": None, "text": "hallo"},  # non-numeric end
                {"start": 0.0, "text": "hallo"},  # missing end
                "not a segment",  # not an object
            ],
        },
    )
    backend = GroqBackend(api_key="gk-test", language="nl")

    with pytest.raises(RuntimeError, match="none was usable") as err:
        asyncio.run(backend.transcribe_file_segments(wav))
    assert not isinstance(err.value, NoSpeechError)
    assert str(wav) in str(err.value)


def test_single_upload_all_blank_text_segments_raise_no_speech_error(tmp_path, monkeypatch):
    wav = _tone_wav(tmp_path / "silent.wav", seconds=0.2)
    _patch_client(
        monkeypatch,
        lambda _kwargs: {
            "text": "",
            "segments": [
                {"start": 0.0, "end": 1.0, "text": ""},
                {"start": 1.0, "end": 2.0, "text": "   "},
                {"start": 2.0, "end": 3.0},  # missing text
            ],
        },
    )
    backend = GroqBackend(api_key="gk-test", language="nl")

    with pytest.raises(NoSpeechError, match="may be silent"):
        asyncio.run(backend.transcribe_file_segments(wav))


def test_single_upload_non_numeric_start_with_no_usable_segment_raises_a_plain_runtime_error(tmp_path, monkeypatch):
    wav = _tone_wav(tmp_path / "call.wav", seconds=0.2)
    _patch_client(
        monkeypatch,
        lambda _kwargs: {"text": "", "segments": [{"start": "nope", "end": 1.0, "text": "hallo"}]},
    )
    backend = GroqBackend(api_key="gk-test", language="nl")

    with pytest.raises(RuntimeError, match="none was usable") as err:
        asyncio.run(backend.transcribe_file_segments(wav))
    assert not isinstance(err.value, NoSpeechError)


def test_single_upload_mixed_blank_and_usable_entries_return_the_usable_ones(tmp_path, monkeypatch):
    wav = _tone_wav(tmp_path / "call.wav", seconds=0.2)
    _patch_client(
        monkeypatch,
        lambda _kwargs: {
            "text": "hallo",
            "segments": [
                {"start": 2.0, "end": 3.0, "text": "   "},  # EMPTY, skipped
                {"start": 0.0, "end": 1.0, "text": " hallo "},  # usable
                {"start": 3.0, "end": 4.0},  # EMPTY, skipped
            ],
        },
    )
    backend = GroqBackend(api_key="gk-test", language="nl")

    segments = asyncio.run(backend.transcribe_file_segments(wav))

    assert segments == [{"start": 0.0, "end": 1.0, "text": "hallo"}]


def test_chunked_all_empty_raises_no_speech_error(tmp_path, monkeypatch):
    wav = _tone_wav(tmp_path / "silent.wav", seconds=1.0)
    client = _patch_client(monkeypatch, lambda _kwargs: {"text": "", "segments": []})
    backend = GroqBackend(api_key="gk-test", max_file_bytes=6000)

    with pytest.raises(NoSpeechError, match="no timestamped segments"):
        asyncio.run(backend.transcribe_file_segments(wav))
    assert len(client.calls) > 2


def test_chunked_raw_segments_that_all_normalise_away_raise_a_plain_runtime_error(tmp_path, monkeypatch):
    wav = _tone_wav(tmp_path / "silent.wav", seconds=1.0)
    _patch_client(
        monkeypatch,
        lambda _kwargs: {
            "text": "hallo",
            "segments": [
                {"start": 0.0, "end": 1.0},  # no text
                {"start": "nope", "end": 1.0, "text": "hallo"},  # non-numeric start
                "not a segment",  # not an object
            ],
        },
    )
    backend = GroqBackend(api_key="gk-test", max_file_bytes=6000)

    with pytest.raises(RuntimeError, match="none was usable") as err:
        asyncio.run(backend.transcribe_file_segments(wav))
    assert not isinstance(err.value, NoSpeechError)
    assert str(wav) in str(err.value)


def test_chunked_all_blank_text_segments_raise_no_speech_error(tmp_path, monkeypatch):
    wav = _tone_wav(tmp_path / "silent.wav", seconds=1.0)
    client = _patch_client(
        monkeypatch,
        lambda _kwargs: {
            "text": "",
            "segments": [
                {"start": 0.0, "end": 1.0, "text": "   "},
                {"start": 1.0, "end": 2.0},  # missing text
            ],
        },
    )
    backend = GroqBackend(api_key="gk-test", max_file_bytes=6000)

    with pytest.raises(NoSpeechError, match="may be silent"):
        asyncio.run(backend.transcribe_file_segments(wav))
    assert len(client.calls) > 2


def test_chunked_non_numeric_start_with_no_usable_segment_raises_a_plain_runtime_error(tmp_path, monkeypatch):
    wav = _tone_wav(tmp_path / "silent.wav", seconds=1.0)
    _patch_client(
        monkeypatch,
        lambda _kwargs: {"text": "", "segments": [{"start": "nope", "end": 1.0, "text": "hallo"}]},
    )
    backend = GroqBackend(api_key="gk-test", max_file_bytes=6000)

    with pytest.raises(RuntimeError, match="none was usable") as err:
        asyncio.run(backend.transcribe_file_segments(wav))
    assert not isinstance(err.value, NoSpeechError)
    assert str(wav) in str(err.value)


def test_chunked_mixed_blank_and_usable_entries_return_the_usable_ones(tmp_path, monkeypatch):
    wav = _tone_wav(tmp_path / "long.wav", seconds=1.0)
    client = _patch_client(
        monkeypatch,
        lambda _kwargs: {
            "text": "hallo",
            "segments": [
                {"start": 0.0, "end": 0.1, "text": "   "},  # EMPTY, skipped
                {"start": 0.1, "end": 0.2, "text": " hallo "},  # usable
            ],
        },
    )
    backend = GroqBackend(api_key="gk-test", max_file_bytes=6000)

    segments = asyncio.run(backend.transcribe_file_segments(wav))

    assert len(segments) == len(client.calls)
    assert all(segment["text"] == "hallo" for segment in segments)


def test_chunked_malformed_chunk_is_a_plain_runtime_error(tmp_path, monkeypatch):
    wav = _tone_wav(tmp_path / "silent.wav", seconds=1.0)
    _patch_client(monkeypatch, lambda _kwargs: {"text": "hallo"})
    backend = GroqBackend(api_key="gk-test", max_file_bytes=6000)

    with pytest.raises(RuntimeError, match="malformed response") as err:
        asyncio.run(backend.transcribe_file_segments(wav))
    assert not isinstance(err.value, NoSpeechError)


def test_http_failure_raises_clearly(tmp_path, monkeypatch):
    wav = _tone_wav(tmp_path / "call.wav", seconds=0.1)
    _patch_client(monkeypatch, lambda _kwargs: httpx.ConnectError("boom"))
    backend = GroqBackend(api_key="gk-test")

    with pytest.raises(RuntimeError, match="Groq transcription request failed"):
        asyncio.run(backend.transcribe_file_segments(wav))


def test_oversized_non_wav_raises_a_clear_error(tmp_path, monkeypatch):
    path = tmp_path / "not-a-wav.bin"
    path.write_bytes(b"x" * 7000)
    _patch_client(monkeypatch, _chunk_responder)
    backend = GroqBackend(api_key="gk-test", max_file_bytes=6000)

    with pytest.raises(RuntimeError, match="not a readable WAV"):
        asyncio.run(backend.transcribe_file_segments(path))


def test_transcribe_file_joins_chunk_text_for_a_large_file(tmp_path, monkeypatch):
    wav = _tone_wav(tmp_path / "long.wav", seconds=1.0)
    client = _patch_client(monkeypatch, _chunk_responder)
    backend = GroqBackend(api_key="gk-test", max_file_bytes=6000)

    text = asyncio.run(backend.transcribe_file(wav))

    assert text.split() == ["chunk"] * len(client.calls)
