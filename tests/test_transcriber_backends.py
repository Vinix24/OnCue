import asyncio
import logging

import numpy as np
import pytest

from oncue.modules.transcriber import backends as backends_pkg
from oncue.modules.transcriber.backends import TranscriberModelNotReadyError, create_backend
from oncue.modules.transcriber.backends.mlx_backend import MlxWhisperBackend
from oncue.modules.transcriber.backends.whisper_cpp_backend import WhisperCppBackend


def _make_whisper_cpp_artifacts(tmp_path):
    """Create an executable stub binary + model file for the whisper.cpp backend.

    WhisperCppBackend only validates that both paths exist and that the binary is
    executable at construction; it does not load the model, so stub files suffice.
    """
    binary = tmp_path / "whisper-cli"
    model = tmp_path / "ggml-large-v3-turbo.bin"
    binary.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    binary.chmod(0o755)
    model.write_text("model", encoding="utf-8")
    return binary, model


MLX_REPO = "mlx-community/whisper-large-v3-turbo"


def _cache_mlx_weights(monkeypatch: pytest.MonkeyPatch, tmp_path, repo: str = MLX_REPO) -> None:
    """Put a snapshot of ``repo`` into an isolated hub cache and point the hub env at it."""
    hub = tmp_path / "hub"
    snapshot = hub / ("models--" + repo.replace("/", "--")) / "snapshots" / "abc123"
    snapshot.mkdir(parents=True)
    (snapshot / "weights.safetensors").write_bytes(b"weights")
    monkeypatch.setenv("HF_HUB_CACHE", str(hub))


def _empty_mlx_cache(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    hub = tmp_path / "empty-hub"
    hub.mkdir()
    monkeypatch.setenv("HF_HUB_CACHE", str(hub))


def _hub_calls(monkeypatch: pytest.MonkeyPatch) -> list[tuple]:
    """Patch the hub download functions mlx-whisper uses; record every call."""
    import huggingface_hub

    calls: list[tuple] = []

    def _record(*args, **kwargs):
        calls.append((args, kwargs))
        raise AssertionError("the Hugging Face hub must not be called")

    for name in ("snapshot_download", "hf_hub_download"):
        monkeypatch.setattr(huggingface_hub, name, _record)
    return calls


def test_missing_ggml_model_without_cached_mlx_weights_builds_no_backend(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    binary, _model = _make_whisper_cpp_artifacts(tmp_path)
    _empty_mlx_cache(monkeypatch, tmp_path)
    monkeypatch.setattr(backends_pkg, "_mlx_whisper_unusable_reason", lambda: None)
    calls = _hub_calls(monkeypatch)
    built: list[object] = []
    monkeypatch.setattr(backends_pkg, "MlxWhisperBackend", lambda **kw: built.append(kw))

    with pytest.raises(TranscriberModelNotReadyError, match="download"):
        create_backend(
            {
                "backend": "whisper.cpp",
                "whisper_cpp_binary": str(binary),
                "whisper_cpp_model_path": str(tmp_path / "missing.bin"),
            }
        )

    assert built == []
    assert calls == []


@pytest.mark.parametrize("module_available", [True, False], ids=["binary-missing", "module-unavailable"])
def test_whisper_cpp_unbuildable_falls_back_to_mlx_without_cached_weights(
    monkeypatch: pytest.MonkeyPatch, tmp_path, module_available: bool
) -> None:
    _empty_mlx_cache(monkeypatch, tmp_path)
    monkeypatch.setattr(backends_pkg, "_mlx_whisper_unusable_reason", lambda: None)
    if not module_available:
        monkeypatch.setattr(backends_pkg, "WhisperCppBackend", None)

    backend = create_backend(
        {"backend": "whisper.cpp", "whisper_cpp_binary": str(tmp_path / "nope")}
    )

    assert isinstance(backend, MlxWhisperBackend)


def test_missing_ggml_model_on_non_macos_reports_the_platform(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    binary, _model = _make_whisper_cpp_artifacts(tmp_path)
    _empty_mlx_cache(monkeypatch, tmp_path)
    monkeypatch.setattr(backends_pkg.sys, "platform", "linux")

    with pytest.raises(RuntimeError, match="mlx-whisper requires macOS") as excinfo:
        create_backend(
            {
                "backend": "whisper.cpp",
                "whisper_cpp_binary": str(binary),
                "whisper_cpp_model_path": str(tmp_path / "missing.bin"),
            }
        )

    # Windows and Intel Macs have no fallback; a transcription job still has to wait for the download (OI-140).
    assert isinstance(excinfo.value, TranscriberModelNotReadyError)


def test_not_ready_error_is_a_runtime_error() -> None:
    # setup_speed.measure_realtime_factor catches RuntimeError and reports a failed check.
    assert issubclass(TranscriberModelNotReadyError, RuntimeError)


def test_present_ggml_model_returns_whisper_cpp_even_when_mlx_is_not_cached(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    binary, model = _make_whisper_cpp_artifacts(tmp_path)
    _empty_mlx_cache(monkeypatch, tmp_path)
    calls = _hub_calls(monkeypatch)

    backend = create_backend(
        {
            "backend": "whisper.cpp",
            "whisper_cpp_binary": str(binary),
            "whisper_cpp_model_path": str(model),
        }
    )

    assert isinstance(backend, WhisperCppBackend)
    assert calls == []


def test_missing_ggml_model_falls_back_to_mlx_when_weights_are_cached(
    monkeypatch: pytest.MonkeyPatch, tmp_path, caplog: pytest.LogCaptureFixture
) -> None:
    binary, _model = _make_whisper_cpp_artifacts(tmp_path)
    _cache_mlx_weights(monkeypatch, tmp_path)
    monkeypatch.setattr(backends_pkg, "_mlx_whisper_unusable_reason", lambda: None)
    caplog.set_level(logging.WARNING)

    backend = create_backend(
        {
            "backend": "whisper.cpp",
            "whisper_cpp_binary": str(binary),
            "whisper_cpp_model_path": str(tmp_path / "missing.bin"),
        }
    )

    assert isinstance(backend, MlxWhisperBackend)
    assert "Falling back to mlx-whisper" in caplog.text


def test_mlx_weights_cached_edge_cases(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    from oncue.modules.transcriber.backends import mlx_weights_cached

    monkeypatch.setenv("HF_HUB_CACHE", str(tmp_path / "does-not-exist"))
    assert mlx_weights_cached(MLX_REPO) is False
    hub = tmp_path / "hub"
    (hub / "models--org--name" / "snapshots").mkdir(parents=True)  # repo dir, no snapshot
    monkeypatch.setenv("HF_HUB_CACHE", str(hub))
    assert mlx_weights_cached("org/name") is False
    snapshot = hub / "models--org--name" / "snapshots" / "rev"
    snapshot.mkdir()
    (snapshot / "weights.npz").write_bytes(b"weights")
    assert mlx_weights_cached("org/name") is True
    assert mlx_weights_cached(str(tmp_path)) is True  # a local directory needs no hub


@pytest.mark.parametrize("files", [[], ["config.json"]], ids=["empty", "partial"])
def test_snapshot_without_weights_file_is_not_cached(
    monkeypatch: pytest.MonkeyPatch, tmp_path, files: list[str]
) -> None:
    snapshot = tmp_path / "models--org--name" / "snapshots" / "rev"
    snapshot.mkdir(parents=True)
    for name in files:
        (snapshot / name).write_text("{}")
    monkeypatch.setenv("HF_HUB_CACHE", str(tmp_path))
    assert backends_pkg.mlx_weights_cached("org/name") is False


def test_create_backend_default_is_whisper_cpp_with_graceful_fallback(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _cache_mlx_weights(monkeypatch, tmp_path)
    # The default backend is now whisper.cpp. When the compiled binary is absent,
    # create_backend must degrade to mlx-whisper instead of crashing the engine.
    missing = tmp_path / "nope" / "whisper-cli"
    monkeypatch.setenv("WHISPER_CPP_BINARY", str(missing))
    caplog.set_level(logging.WARNING)

    backend = create_backend()  # no backend key -> default whisper.cpp

    assert isinstance(backend, MlxWhisperBackend)
    assert "whisper.cpp binary not found" in caplog.text


def test_create_backend_rejects_unknown_backend() -> None:
    with pytest.raises(ValueError):
        create_backend({"backend": "unknown"})


def test_create_backend_whisper_cpp_missing_binary_falls_back_to_mlx(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _cache_mlx_weights(monkeypatch, tmp_path)
    # whisper.cpp explicitly selected, but the binary path points at nothing:
    # graceful fallback to mlx-whisper, with an actionable warning, no raise.
    missing = tmp_path / "build" / "bin" / "whisper-cli"
    caplog.set_level(logging.WARNING)

    backend = create_backend(
        {
            "backend": "whisper.cpp",
            "language": "en",
            "whisper_cpp_binary": str(missing),
        }
    )

    assert isinstance(backend, MlxWhisperBackend)
    assert backend.language == "en"
    assert "whisper.cpp binary not found" in caplog.text
    assert "scripts/install.sh" in caplog.text
    assert str(missing) in caplog.text


def test_create_backend_whisper_cpp_present_returns_whisper_cpp_backend(
    tmp_path,
) -> None:
    # When the binary (and model) exist, the real whisper.cpp backend is used.
    binary, model = _make_whisper_cpp_artifacts(tmp_path)

    backend = create_backend(
        {
            "backend": "whisper.cpp",
            "language": "en",
            "whisper_cpp_binary": str(binary),
            "whisper_cpp_model_path": str(model),
            "whisper_cpp_threads": 8,
        }
    )

    assert isinstance(backend, WhisperCppBackend)
    assert backend._config.language == "en"  # noqa: SLF001
    assert backend._config.whisper_cpp_threads == 8  # noqa: SLF001


def test_create_backend_supports_whisper_cpp(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    created: dict[str, object] = {}

    class _FakeWhisperCppBackend:
        def __init__(self, config):
            created["language"] = config.language
            created["threads"] = config.whisper_cpp_threads

    monkeypatch.setattr(
        "oncue.modules.transcriber.backends.WhisperCppBackend",
        _FakeWhisperCppBackend,
    )

    binary, model = _make_whisper_cpp_artifacts(tmp_path)
    backend = create_backend(
        {
            "backend": "whisper.cpp",
            "language": "en",
            "whisper_cpp_binary": str(binary),
            "whisper_cpp_model_path": str(model),
            "whisper_cpp_threads": 8,
        }
    )

    assert isinstance(backend, _FakeWhisperCppBackend)
    assert created["language"] == "en"
    assert created["threads"] == 8


@pytest.mark.asyncio
async def test_mlx_backend_start_stop_are_noops(monkeypatch: pytest.MonkeyPatch) -> None:
    backend = MlxWhisperBackend()
    stop_event = asyncio.Event()
    monkeypatch.setattr(MlxWhisperBackend, "_transcribe_sync", lambda self, _audio: "")

    await backend.start(stop_event)
    out = await backend.transcribe(np.zeros(16000, dtype=np.float32))
    await backend.stop()

    assert isinstance(out, str)


@pytest.mark.asyncio
async def test_mlx_backend_transcribe_times_out_to_empty(monkeypatch: pytest.MonkeyPatch) -> None:
    import time

    backend = MlxWhisperBackend(timeout_s=0.05)

    def _slow(self, _audio: np.ndarray) -> str:
        time.sleep(0.3)
        return "te traag"

    monkeypatch.setattr(MlxWhisperBackend, "_transcribe_sync", _slow)

    # Bounded: a wedged decode degrades to empty instead of stalling forever.
    out = await asyncio.wait_for(
        backend.transcribe(np.zeros(16000, dtype=np.float32)), timeout=2.0
    )

    assert out == ""


@pytest.mark.asyncio
async def test_mlx_backend_warmup_uses_silence(monkeypatch: pytest.MonkeyPatch) -> None:
    backend = MlxWhisperBackend()
    seen: dict[str, object] = {}

    def _fake_transcribe_sync(self, audio: np.ndarray) -> str:
        seen["shape"] = audio.shape
        seen["dtype"] = audio.dtype
        return ""

    monkeypatch.setattr(MlxWhisperBackend, "_transcribe_sync", _fake_transcribe_sync)

    await backend.warmup()

    assert seen["shape"] == (16000,)
    assert seen["dtype"] == np.float32


@pytest.mark.asyncio
async def test_whisper_cpp_backend_warmup_uses_silence(monkeypatch: pytest.MonkeyPatch) -> None:
    backend = object.__new__(WhisperCppBackend)
    seen: dict[str, object] = {}

    def _fake_transcribe_chunk(audio: np.ndarray, *, start_ms: int, end_ms: int):
        seen["shape"] = audio.shape
        seen["dtype"] = audio.dtype
        seen["start_ms"] = start_ms
        seen["end_ms"] = end_ms
        return None

    monkeypatch.setattr(backend, "transcribe_chunk", _fake_transcribe_chunk)

    await backend.warmup()

    assert seen["shape"] == (16000,)
    assert seen["dtype"] == np.float32
    assert seen["start_ms"] == 0
    assert seen["end_ms"] == 1000
