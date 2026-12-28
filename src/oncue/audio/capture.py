from __future__ import annotations

import asyncio
import logging
import os
import queue
import subprocess
import sys
import threading
import time
from collections.abc import Awaitable, Callable, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, Protocol, runtime_checkable

import numpy as np

from oncue.audio.tap_health import (
    TapHealth,
    TapHealthTracker,
    describe_silent_stream,
    stream_tap_health,
)
from oncue.core.i18n import t
from oncue.core.paths import resolve_app_resource

if TYPE_CHECKING:
    from oncue.auth.feature_policy import FeaturePolicy

logger = logging.getLogger(__name__)

# PortAudio re-enumeration guard.
#
# sounddevice/PortAudio enumerates devices at first init; later device changes
# (Bluetooth connect/disconnect, A2DP<->HFP profile flaps) stay invisible and
# stale device indices point at dead CoreAudio objects. Re-initializing forces a
# fresh enumeration at session start. sd._terminate() while streams are open
# crashes PortAudio, so re-init is only allowed when zero streams are open. The
# lock + counter make that decision atomic across the mic and system streams.
_pa_lock = threading.Lock()
_active_stream_count = 0


def _reinit_portaudio_and_register(sd: Any) -> None:
    """Re-enumerate PortAudio devices when idle, then count this stream as open.

    Called immediately before a new InputStream is opened, with the already
    imported ``sounddevice`` module. Re-init only fires when no other stream is
    currently open (terminating PortAudio with live streams crashes it). The
    open-stream count is incremented under the same lock so two concurrent stream
    opens cannot both decide they are idle.
    """

    global _active_stream_count
    with _pa_lock:
        if _active_stream_count == 0:
            try:
                sd._terminate()
                sd._initialize()
                logger.info("PortAudio re-initialized (device re-enumeration) at session start.")
            except Exception:
                logger.warning(
                    "PortAudio re-init failed; continuing with existing device enumeration.",
                    exc_info=True,
                )
        _active_stream_count += 1


def _unregister_stream() -> None:
    """Drop this stream from the open-stream count after it has been closed."""

    global _active_stream_count
    with _pa_lock:
        if _active_stream_count > 0:
            _active_stream_count -= 1


def _active_portaudio_stream_count() -> int:
    with _pa_lock:
        return _active_stream_count


@dataclass(frozen=True, slots=True)
class AudioConfig:
    sample_rate: int = 16000
    channels: int = 1
    dtype: str = "float32"
    chunk_size: int = 1024
    mic_device: int | str | None = None
    capture_method: Literal["mic", "audiotee", "blackhole", "wasapi", "replay"] = "audiotee"
    # Process the AudioTee tap follows for the prospect stream when
    # capture_method="audiotee". None (default) means "auto-detect the active
    # meeting app at stream start" -- see resolve_meeting_app_target(). Set
    # explicitly to skip auto-detection.
    target_process: str | None = None
    audiotee_path: str = str(resolve_app_resource("bin/audiotee"))
    # Prospect-stream routing gate, independent of `capture_method`. "blackhole"
    # (default, historical name) does NOT force the BlackHole virtual device --
    # it means "use whatever `capture_method` says" (audiotee video-tap,
    # blackhole, or mic-only) for the prospect stream. "audiotee_call" overrides
    # `capture_method` entirely and routes the prospect stream through the Pro
    # telephony process-tap (CallTapStream) for phone calls that bypass virtual
    # audio devices (iPhone-relay).
    prospect_source: Literal["blackhole", "audiotee_call"] = "blackhole"
    # Process whose audio the call-tap follows. avconferenced is the macOS
    # telephony daemon behind FaceTime/Phone-relay.
    call_process_name: str = "avconferenced"
    # Replay path (capture_method="replay"): directory holding a recorded
    # session as self.wav + prospect.wav (16 kHz mono), replayed through the
    # live pipeline instead of capturing real hardware. REPLAY_SESSION_DIR.
    replay_session_dir: str | None = None
    # Playback speed multiplier for the replay path (REPLAY_SPEED): 1.0 plays
    # the recording back at real-time pace, 2.0 at double speed.
    replay_speed: float = 1.0
    # WASAPI loopback endpoint override (AUDIO_WASAPI_ENDPOINT_NAME, Windows
    # only). None (default) follows whatever Windows currently calls the
    # default playback device -- see WasapiLoopbackStream, which also
    # re-attaches when that default changes mid-call. A name matches
    # case-insensitively against soundcard.all_speakers() by substring; when
    # set but no endpoint matches, the stream warns once and falls back to the
    # default device instead of failing the call.
    wasapi_endpoint_name: str | None = None
    # Windows capture route (WINDOWS_CAPTURE_ROUTE): "endpoint" (default, the
    # WASAPI endpoint loopback above) or "process" (opt-in process loopback,
    # see audio/wasapi_process.py). Unknown values fall back to "endpoint".
    windows_capture_route: str = "endpoint"
    # --- Windows endpoint follow (ADR-008; WINDOWS_ENDPOINT_FOLLOW) ---
    # Off by default: the loopback taps the default output exactly as before
    # and no extra COM call is made. On (and with no matched
    # AUDIO_WASAPI_ENDPOINT_NAME): follow the render endpoint where a call app
    # has an active session.
    windows_endpoint_follow: bool = False


@runtime_checkable
class AudioStream(Protocol):
    def start(self) -> None: ...

    def stop(self) -> None: ...

    def read(self) -> np.ndarray | None: ...


class _ManagedAudioStream(AbstractContextManager[AudioStream]):
    def __init__(self, stream: AudioStream) -> None:
        self._stream = stream

    def __enter__(self) -> AudioStream:
        self._stream.start()
        return self._stream

    def __exit__(self, exc_type, exc, tb) -> bool:
        self._stream.stop()
        return False


def managed_audio_stream(stream: AudioStream) -> AbstractContextManager[AudioStream]:
    """Context manager that guarantees stream stop on exit."""

    return _ManagedAudioStream(stream)


def _drop_oldest_and_put(q: queue.Queue[np.ndarray], item: np.ndarray) -> None:
    try:
        q.put_nowait(item)
    except queue.Full:
        try:
            q.get_nowait()
        except queue.Empty:
            pass
        try:
            q.put_nowait(item)
        except queue.Full:
            pass


def _find_pid_posix(process_name: str, *, exact: bool) -> int | None:
    """Find a process PID using ``pgrep`` (POSIX only)."""
    args = ["pgrep", "-x", process_name] if exact else ["pgrep", "-f", process_name]
    try:
        out = subprocess.check_output(args, stderr=subprocess.DEVNULL)
    except (subprocess.CalledProcessError, FileNotFoundError):
        return None
    text = out.decode().strip()
    if not text:
        return None
    try:
        return int(text.splitlines()[0].strip())
    except ValueError:
        return None


def _find_pid_win32(process_name: str, *, exact: bool) -> int | None:
    """Find a process PID using ``tasklist`` (Windows only).

    On Windows, process names typically end with ``.exe``. For **exact** match
    the filter checks the image name literally (with and without the ``.exe``
    suffix so callers can pass either form). For **fuzzy** match every running
    process is listed and filtered by substring match against the image name.
    """
    try:
        if exact:
            # Try the name as-is first, then with .exe appended if not already present.
            candidates = [process_name]
            if not process_name.lower().endswith(".exe"):
                candidates.append(process_name + ".exe")
            for candidate in candidates:
                out = subprocess.check_output(
                    ["tasklist", "/FI", f"IMAGENAME eq {candidate}", "/NH", "/FO", "CSV"],
                    stderr=subprocess.DEVNULL,
                )
                text = out.decode("utf-8", errors="replace").strip()
                if not text:
                    continue
                # CSV: "image.exe","1234","Services","0","12,345 K"
                first_line = text.splitlines()[0].strip()
                if not first_line or first_line.startswith("INFO:"):
                    continue
                parts = first_line.split(",")
                if len(parts) >= 2:
                    pid_str = parts[1].strip('"').strip()
                    if pid_str.isdigit():
                        return int(pid_str)
            return None

        # Fuzzy: list all processes and filter by substring.
        out = subprocess.check_output(
            ["tasklist", "/NH", "/FO", "CSV"],
            stderr=subprocess.DEVNULL,
        )
        needle = process_name.lower()
        for line in out.decode("utf-8", errors="replace").strip().splitlines():
            parts = line.split(",")
            if len(parts) < 2:
                continue
            image = parts[0].strip('"').strip()
            if needle in image.lower():
                pid_str = parts[1].strip('"').strip()
                if pid_str.isdigit():
                    return int(pid_str)
        return None
    except (subprocess.CalledProcessError, FileNotFoundError):
        return None


def _find_pid_exact(process_name: str) -> int | None:
    """Find a process PID by exact name match (cross-platform).

    On POSIX this delegates to ``pgrep -x``; on Windows to ``tasklist``
    with an exact image-name filter.
    """
    if sys.platform == "win32":
        return _find_pid_win32(process_name, exact=True)
    return _find_pid_posix(process_name, exact=True)


def _find_pid_fuzzy(process_name: str) -> int | None:
    """Find a process PID by substring match (cross-platform).

    On POSIX this delegates to ``pgrep -f``; on Windows it lists every
    running process and filters by substring against the image name.
    """
    if sys.platform == "win32":
        return _find_pid_win32(process_name, exact=False)
    return _find_pid_posix(process_name, exact=False)


def _find_pid(process_name: str) -> int | None:
    return _find_pid_exact(process_name) or _find_pid_fuzzy(process_name)


# Common meeting apps for the FREE-tier AudioTee/WASAPI video-prospect tap,
# checked in this order by resolve_meeting_app_target(). Google Meet has no
# dedicated desktop app, so it is detected via its host browser process
# instead; Teams and Zoom ship their own app processes.
#
# macOS process names (as reported by ``pgrep -x``) differ from Windows image
# names (as reported by ``tasklist``), so the candidate list is platform-aware
# -- see _default_meeting_app_candidates(), which dispatches on ``sys.platform``
# the same way ``_find_pid_win32``/``_find_pid_posix`` already do for the PID
# lookup itself. Teams ships two Windows image names depending on which client
# generation is installed (classic ``Teams.exe`` vs. the newer ``ms-teams.exe``
# rewrite), so both are listed as separate candidates; matching stays exact
# for both, same as macOS -- if a user somehow runs both at once that is
# treated as the same "ambiguous" case as any other two candidates running
# together.
_MEETING_APP_CANDIDATES_MACOS: tuple[str, ...] = ("Google Chrome", "Microsoft Teams", "zoom.us")
_MEETING_APP_CANDIDATES_WIN32: tuple[str, ...] = ("chrome.exe", "Teams.exe", "ms-teams.exe", "Zoom.exe")


def _default_meeting_app_candidates(*, platform: str = sys.platform) -> tuple[str, ...]:
    """Return the platform-appropriate default meeting-app candidate list.

    ``platform`` is injectable so tests can exercise the win32 branch on
    macOS CI, mirroring ``normalize_capture_method``/``resolve_prospect_source``
    below.
    """

    if platform == "win32":
        return _MEETING_APP_CANDIDATES_WIN32
    return _MEETING_APP_CANDIDATES_MACOS


# Backward-compatible module-level constant, resolved once at import time for
# the actual running platform -- this is what AutostartMonitorConfig's dataclass
# field default (and any other caller that just wants "the current platform's
# candidates") picks up.
MEETING_APP_CANDIDATES: tuple[str, ...] = _default_meeting_app_candidates()


def resolve_meeting_app_target(
    candidates: Sequence[str] | None = None,
    *,
    platform: str = sys.platform,
) -> tuple[str | None, int | None, list[str]]:
    """Detect which known meeting app is running, so AudioTee needs no manual config.

    Checks each candidate process name with an exact-match ``pgrep -x``/
    ``tasklist`` lookup (via ``_find_pid_exact``, which itself dispatches on
    ``sys.platform``) -- deliberately not the fuzzy fallback in ``_find_pid``,
    since a broad substring match here would make unrelated helper processes
    look like "another app is open" and defeat the ambiguity check below.

    ``candidates`` defaults to the platform-appropriate
    ``_default_meeting_app_candidates(platform=platform)`` -- macOS process
    names on darwin, Windows image names on win32. Pass an explicit sequence
    to override the platform default entirely; an explicit value always wins,
    it is never merged with or replaced by the platform default. ``platform``
    is injectable for tests; it only affects which default candidates are
    chosen, not the underlying PID lookup (that still dispatches on the real
    ``sys.platform`` inside ``_find_pid_exact``).

    Returns ``(process_name, pid, running_candidates)``:

    - ``process_name``/``pid`` are set only when *exactly one* candidate
      process is running -- that is the only case auto-detection can trust.
    - ``running_candidates`` lists every candidate found running (0, 1, or
      several), so a caller can build an actionable message: which app to
      open (0 found) or which extra app to close (more than 1 found).

    Known caveat: matching by process name only confirms the app is open, not
    that it is actively in a meeting. For Chrome specifically this cannot
    distinguish "running Google Meet" from "running anything unrelated", and
    tapping the main "Google Chrome"/``chrome.exe`` process may not carry tab
    audio if Chrome renders it through a helper/utility subprocess instead --
    this has not been verified against a real Google Meet call.
    """

    if candidates is None:
        candidates = _default_meeting_app_candidates(platform=platform)

    running: list[tuple[str, int]] = []
    for name in candidates:
        pid = _find_pid_exact(name)
        if pid is not None:
            running.append((name, pid))
    if len(running) == 1:
        name, pid = running[0]
        return name, pid, [name]
    return None, None, [name for name, _ in running]


def _meeting_app_detection_warning(running_candidates: list[str]) -> str:
    """Build the actionable warning shown when meeting-app auto-detection fails."""

    if running_candidates:
        apps = ", ".join(running_candidates)
        return t("audio.meeting_apps_ambiguous", apps=apps)
    return t("audio.meeting_app_not_found")


def _audiotee_setup_failure_message(process_label: str, diagnostic: str) -> str:
    """Build the actionable warning shown when the AudioTee tap fails to start.

    The most common real-world cause is a missing macOS Core Audio
    process-tap permission (added in macOS 14.4), so granting that permission
    is the primary suggested fix. The exact OSStatus/error text AudioTee
    reports for a permission denial has not been confirmed against a real
    denied-permission Mac, so this stays deliberately general instead of
    pattern-matching one specific error string.
    """

    detail = f" (audiotee: {diagnostic})" if diagnostic else ""
    return t("audio.tap_setup_failed", process=process_label, detail=detail)


def normalize_capture_method(method: str | None, *, platform: str = sys.platform) -> str:
    """Resolve ``capture_method`` to a platform-valid value.

    ``platform`` is injectable so tests can exercise the win32 branch on
    macOS CI without a real Windows host. On win32, the macOS-only methods
    (``audiotee``/``blackhole``) and an unset value normalize to ``wasapi``;
    ``mic``/``wasapi`` are honored as-is. On any other platform, the
    Windows-only ``wasapi`` and an unset value normalize to ``audiotee``;
    other values are left unchanged.
    """

    normalized = (method or "").strip().lower()
    if platform == "win32":
        if normalized in {"audiotee", "blackhole"}:
            logger.warning(
                "capture_method=%r is macOS-only; using 'wasapi' on Windows instead.",
                normalized,
            )
            return "wasapi"
        if not normalized:
            return "wasapi"
        return normalized
    if normalized == "wasapi":
        logger.warning("capture_method='wasapi' is Windows-only; using 'audiotee' instead.")
        return "audiotee"
    if not normalized:
        return "audiotee"
    return normalized


def resolve_prospect_source(
    env_value: str | None,
    start_call_config: dict[str, Any] | None,
    *,
    platform: str = sys.platform,
) -> Literal["blackhole", "audiotee_call"]:
    """Resolve the prospect-stream source.

    The start_call config (``prospect_source`` key) takes precedence over the
    ``PROSPECT_SOURCE`` env value so an operator can switch to the phone-call
    tap per call without restarting. Unknown values fall back to ``blackhole``
    so a typo never silently disables the prospect stream.

    ``platform`` is injectable for tests. On win32 the phone-call tap
    (``audiotee_call``) is never returned -- WASAPI whole-endpoint loopback
    has no equivalent to the macOS telephony process-tap, so the value
    neutralizes to ``blackhole`` instead.
    """

    raw: str | None = None
    if isinstance(start_call_config, dict):
        candidate = start_call_config.get("prospect_source")
        if isinstance(candidate, str) and candidate.strip():
            raw = candidate
    if raw is None:
        raw = env_value
    source = (raw or "blackhole").strip().lower()
    if source not in {"blackhole", "audiotee_call"}:
        logger.warning("Invalid prospect_source=%r, falling back to 'blackhole'.", raw)
        return "blackhole"
    if platform == "win32" and source == "audiotee_call":
        logger.warning(
            "prospect_source='audiotee_call' (phone-call tap) is not available on Windows; falling back to 'blackhole'."
        )
        return "blackhole"
    return source  # type: ignore[return-value]


def make_audio_warning_broadcaster(
    loop: asyncio.AbstractEventLoop,
    broadcast_warning: Callable[[dict[str, Any]], Awaitable[None]],
) -> Callable[[dict[str, Any]], None]:
    """Build a thread-safe callback that broadcasts an audio_warning payload.

    Streams run their subprocess readers in background threads, so a warning
    raised there (subprocess crash, PID loss) cannot await the coaching
    broadcast directly. The returned callable schedules the async broadcast on
    the orchestrator loop via ``run_coroutine_threadsafe`` and never raises into
    the caller thread.
    """

    def _emit(payload: dict[str, Any]) -> None:
        async def _run() -> None:
            try:
                await broadcast_warning(payload)
            except Exception:
                logger.warning("Failed to broadcast audio_warning payload", exc_info=True)

        try:
            asyncio.run_coroutine_threadsafe(_run(), loop)
        except Exception:
            logger.warning("Failed to schedule audio_warning broadcast", exc_info=True)

    return _emit


def _import_sounddevice():
    import sounddevice as sd  # type: ignore[import-not-found]

    return sd


def list_audio_devices() -> list[dict[str, Any]]:
    sd = _import_sounddevice()
    devices = sd.query_devices()
    listed: list[dict[str, Any]] = []
    for index, device in enumerate(devices):
        listed.append({"index": index, **dict(device)})
    return listed


def get_default_output_device() -> dict[str, Any] | None:
    sd = _import_sounddevice()
    default_device = getattr(sd, "default", None)
    output_index = None
    if default_device is not None:
        try:
            output_index = default_device.device[1]
        except (AttributeError, IndexError, TypeError):
            output_index = None
    if output_index in (None, -1):
        return None
    devices = list_audio_devices()
    for device in devices:
        if device["index"] == output_index:
            return device
    return None


def find_input_device(device_name: str) -> dict[str, Any] | None:
    needle = device_name.strip().lower()
    if not needle:
        return None
    for device in list_audio_devices():
        if int(device.get("max_input_channels", 0) or 0) <= 0:
            continue
        if needle in str(device.get("name", "")).lower():
            return device
    return None


def get_default_input_device() -> dict[str, Any] | None:
    sd = _import_sounddevice()
    default_device = getattr(sd, "default", None)
    input_index = None
    if default_device is not None:
        try:
            input_index = default_device.device[0]
        except (AttributeError, IndexError, TypeError):
            input_index = None
    if input_index in (None, -1):
        return None
    devices = list_audio_devices()
    for device in devices:
        if device["index"] == input_index:
            return device
    return None


def resolve_mic_device(raw: int | str | None) -> int | str | None:
    """Normalize a configured ``MIC_INPUT_DEVICE`` value before it reaches PortAudio.

    An unset ``MIC_INPUT_DEVICE`` reaches here as ``""``, not ``None``:
    ``.env.example`` ships the key with no value, and ``os.getenv`` returns that
    empty string rather than falling back to a default. sounddevice/PortAudio
    treats a *string* device argument as a name-substring query, and ``""`` is a
    substring of every device name -- so as soon as more than one input device
    is present, opening the stream raises ``"Multiple input devices found for
    ''"`` instead of using the default. Blank is normalized to ``None`` here,
    which sounddevice already resolves correctly to PortAudio's own default
    input device (unaffected by this function, and how ``device=None`` already
    behaved before ``MIC_INPUT_DEVICE`` existed).

    An explicit ``int`` index or non-blank device-name string is returned
    unchanged.
    """
    if isinstance(raw, str) and not raw.strip():
        return None
    return raw


def describe_available_input_devices() -> str:
    """Best-effort listing of input devices, for an actionable error message.

    Used only after PortAudio has already failed to open a mic stream with the
    resolved (non-ambiguous) device value, so a device-enumeration failure here
    must not shadow the original error -- it degrades to a note instead.
    """
    try:
        input_devices = [d for d in list_audio_devices() if int(d.get("max_input_channels", 0) or 0) > 0]
    except Exception:
        return "(could not enumerate audio devices)"
    if not input_devices:
        return "(no input devices found)"
    return "\n".join(f"  [{d['index']}] {d['name']}" for d in input_devices)


def check_device_health(device_name: str) -> tuple[bool, float]:
    """Record 2s from device, return (has_audio, mean_level)."""

    sd = _import_sounddevice()
    if device_name.strip().lower() == "default":
        device = get_default_input_device()
    else:
        device = find_input_device(device_name)
    if device is None:
        return False, 0.0

    samplerate = 48000
    frames = int(2 * samplerate)
    channels = min(max(int(device.get("max_input_channels", 1) or 1), 1), 2)
    record_seconds = frames / samplerate

    def _await_recording() -> None:
        try:
            sd.wait()
        except Exception:
            pass

    try:
        recording = sd.rec(
            frames,
            samplerate=samplerate,
            channels=channels,
            device=int(device["index"]),
            dtype="float32",
        )
        # sd.wait() has no native timeout; a wedged Core Audio device would block
        # this startup probe forever. Bound the wait to the capture duration plus
        # a small margin and abandon the read if the device never delivers.
        waiter = threading.Thread(target=_await_recording, name="device-health-wait", daemon=True)
        waiter.start()
        waiter.join(timeout=record_seconds + 3.0)
        if waiter.is_alive():
            try:
                sd.stop()
            except Exception:
                pass
            return False, 0.0
    except Exception:
        return False, 0.0

    level = float(np.mean(np.abs(recording)))
    return level > 0.0005, level


# The microphone track must follow the wall clock for the whole call. A paused
# device (Bluetooth profile switch) or a vanished one (headset off, USB pulled)
# otherwise leaves a hole in the track and everything after it lands too early.
MIC_CATCHUP_THRESHOLD_S = 1.0
MIC_STALL_THRESHOLD_S = 2.0
MIC_REOPEN_INTERVAL_S = 1.0
MIC_SWITCHBACK_INTERVAL_S = 2.0
MIC_WATCHDOG_POLL_S = 0.25
MIC_DEFAULT_DEBOUNCE_S = 1.0
# PortAudio's MME host API truncates device names to this many characters.
_MME_NAME_LIMIT = 31


def _same_device_name(a: str, b: str) -> bool:
    return a[:_MME_NAME_LIMIT] == b[:_MME_NAME_LIMIT]


def _live_input_names() -> list[str] | None:
    """Names of the input endpoints present right now, or None when unknowable.

    PortAudio's own list only refreshes while no PortAudio stream is open, so it
    cannot see a device return while a fallback microphone is running.
    ``soundcard`` asks the OS directly. Runs on the watchdog thread, so on
    Windows that thread joins the COM apartment for the call.
    """
    from oncue.audio import wasapi

    joined = wasapi._com_initialize_mta()
    try:
        sc = wasapi._import_soundcard()
        return [str(getattr(m, "name", "") or "") for m in sc.all_microphones()]
    except Exception:
        return None
    finally:
        if joined:
            wasapi._com_uninitialize()


def _live_default_input_name() -> str | None:
    """Read the OS default directly, without refreshing PortAudio's cached list."""
    from oncue.audio import wasapi

    joined = wasapi._com_initialize_mta()
    try:
        name = wasapi._import_soundcard().default_microphone().name
        if not isinstance(name, str) or not name.strip():
            raise ValueError("OS default input has no device name")
        return name
    except Exception:
        logger.warning("Could not read the OS default microphone; keeping the current input.", exc_info=True)
        return None
    finally:
        if joined:
            wasapi._com_uninitialize()


class MicStream:
    def __init__(
        self,
        config: AudioConfig,
        *,
        queue_maxsize: int = 100,
        device: int | str | None = None,
        catchup_threshold_s: float = MIC_CATCHUP_THRESHOLD_S,
        stall_threshold_s: float = MIC_STALL_THRESHOLD_S,
        reopen_interval_s: float = MIC_REOPEN_INTERVAL_S,
        switchback_interval_s: float = MIC_SWITCHBACK_INTERVAL_S,
        watchdog_poll_s: float = MIC_WATCHDOG_POLL_S,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._config = config
        self._device = device
        self._resolved_device: int | str | None = None
        self._queue: queue.Queue[np.ndarray] = queue.Queue(maxsize=queue_maxsize)
        self._stream = None
        # Guards start/stop and every stream swap. The watchdog takes it; stop()
        # joins the watchdog *before* taking it.
        self._lock = threading.Lock()
        # Guards the delivered-chunk arithmetic shared by callback and watchdog.
        self._fill_lock = threading.Lock()
        self._chunks_received = 0
        self._health = TapHealthTracker(is_microphone=True)
        self._catchup_threshold_s = catchup_threshold_s
        self._stall_threshold_s = stall_threshold_s
        self._reopen_interval_s = reopen_interval_s
        self._switchback_interval_s = switchback_interval_s
        self._watchdog_poll_s = watchdog_poll_s
        self._clock = clock
        self._chunk_s = config.chunk_size / config.sample_rate
        self._started = False
        self._stop_event = threading.Event()
        self._watchdog: threading.Thread | None = None
        # Clock origin of the track. Set by the first block of a start(), never earlier:
        # device-open latency must not become padding.
        self._t0: float | None = None
        self._delivered = 0
        self._last_block_at: float | None = None
        self._block_template: tuple[tuple[int, ...], Any] | None = None
        self._orig_name: str | None = None
        self._orig_hostapi: int | None = None
        self._label: str | None = None
        self._on_fallback = False
        self._outage_since: float | None = None
        self._next_reopen_at = 0.0
        self._next_switchback_at = 0.0
        self._next_default_probe_at = 0.0
        self._pending_default: str | None = None
        self._default_since = 0.0
        self._pad_next_block = False

    @property
    def chunks_received(self) -> int:
        return self._chunks_received

    @property
    def device_label(self) -> str:
        if self._label is not None:
            return self._label
        if self._orig_name is not None:
            return self._orig_name
        value = self._resolved_device if self._resolved_device is not None else self._device
        if value is None or (isinstance(value, str) and not value.strip()):
            return "default"
        return str(value)

    def tap_health(self) -> TapHealth:
        return self._health.snapshot()

    # -- real-time callback ------------------------------------------------

    def _expected_chunks(self, now: float) -> int:
        if self._t0 is None:
            return 0
        return int((now - self._t0) / self._chunk_s + 1e-9)

    def _queue_silence(self, count: int) -> None:
        shape, dtype = self._block_template or (
            (self._config.chunk_size, self._config.channels),
            self._config.dtype,
        )
        for _ in range(count):
            _drop_oldest_and_put(self._queue, np.zeros(shape, dtype=dtype))
        self._delivered += count

    def _callback(self, indata: np.ndarray, frames: int, time_info: object, status: object) -> None:
        now = self._clock()
        padded = 0
        with self._fill_lock:
            self._last_block_at = now
            if self._t0 is None:
                # This block is the first chunk of the track.
                self._t0 = now - self._chunk_s
            if self._block_template is None:
                self._block_template = (indata.shape, indata.dtype)
            # The incoming block is the one expected at `now`, so it is not missing.
            missing = self._expected_chunks(now) - self._delivered - 1
            if missing > 0 and (
                self._pad_next_block
                or self._outage_since is not None
                or missing * self._chunk_s > self._catchup_threshold_s
            ):
                self._queue_silence(missing)
                padded = missing
            self._pad_next_block = False
            self._chunks_received += 1
            _drop_oldest_and_put(self._queue, indata.copy())
            self._delivered += 1
        if padded:
            logger.info(
                "Mic track caught up after a gap: device=%s filled %.1fs with silence.",
                self.device_label,
                padded * self._chunk_s,
            )
        if self._health.observe(indata):
            logger.info(
                "Mic stream carrying signal: device=%s first audible frame after %s chunks.",
                self.device_label,
                self._chunks_received,
            )

    # -- lifecycle ---------------------------------------------------------

    def start(self) -> None:
        with self._lock:
            if self._started:
                return

            sd = _import_sounddevice()

            _reinit_portaudio_and_register(sd)
            try:
                # Resolve blank/ambiguous MIC_INPUT_DEVICE before it reaches
                # PortAudio -- see resolve_mic_device()'s docstring.
                self._resolved_device = resolve_mic_device(self._device)
                with self._fill_lock:
                    self._reset_run_state()
                self._stream = sd.InputStream(
                    samplerate=self._config.sample_rate,
                    channels=self._config.channels,
                    dtype=self._config.dtype,
                    blocksize=self._config.chunk_size,
                    callback=self._callback,
                    device=self._resolved_device,
                )
                self._stream.start()
            except Exception as exc:
                self._stream = None
                _unregister_stream()
                self._health.mark_attach_failed(t("audio.detail_inputstream_open_failed"))
                if self._resolved_device is None:
                    raise RuntimeError(
                        f"Could not open the default microphone ({exc}). Available input "
                        f"devices:\n{describe_available_input_devices()}\n"
                        "Set MIC_INPUT_DEVICE in .env to one of the indices above."
                    ) from exc
                raise
            self._health.mark_attached(f"mic:{self.device_label}")
            self._started = True
            self._remember_original(sd)
            self._stop_event = threading.Event()
            self._watchdog = threading.Thread(target=self._watchdog_loop, name="mic-watchdog", daemon=True)
            self._watchdog.start()

    def _reset_run_state(self) -> None:
        """Clear clock and watchdog state; runs before the stream can deliver a block."""
        self._t0 = None
        self._delivered = 0
        self._last_block_at = None
        self._block_template = None
        self._label = None
        self._on_fallback = False
        self._outage_since = None
        self._next_default_probe_at = 0.0
        self._pending_default = None
        self._pad_next_block = False

    def stop(self) -> None:
        self._stop_event.set()
        watchdog = self._watchdog
        if watchdog is not None and watchdog is not threading.current_thread():
            watchdog.join(timeout=5.0)
        with self._lock:
            self._watchdog = None
            if not self._started:
                return
            self._started = False
            stream = self._stream
            self._stream = None
            if stream is not None:
                self._close_stream(stream)

    def _close_stream(self, stream: Any) -> None:
        """Stop and close ``stream`` without raising; keeps the register count balanced."""
        try:
            stream.stop()
        except Exception:
            logger.warning("MicStream stop() raised on device=%s", self.device_label, exc_info=True)
        try:
            stream.close()
        except Exception:
            logger.warning("MicStream close() raised on device=%s", self.device_label, exc_info=True)
        finally:
            _unregister_stream()

    def read(self) -> np.ndarray | None:
        try:
            return self._queue.get_nowait()
        except queue.Empty:
            return None

    # -- device identity ---------------------------------------------------

    def _remember_original(self, sd: Any) -> None:
        """Remember the configured device by name and host API.

        PortAudio renumbers its devices on every re-enumeration, so an index is
        worthless after a headset came or went. None means "follow the default".
        """
        self._orig_name = None
        self._orig_hostapi = None
        device = self._resolved_device
        if device is None:
            try:
                info = sd.query_devices(self._stream.device)
                self._label = str(info["name"])
                hostapi = info.get("hostapi")
                self._orig_hostapi = None if hostapi is None else int(hostapi)
            except Exception:
                logger.warning("Could not identify the opened default microphone.", exc_info=True)
            return
        try:
            info = sd.query_devices(device)
            self._orig_name = str(info["name"])
            hostapi = info.get("hostapi") if hasattr(info, "get") else None
            self._orig_hostapi = None if hostapi is None else int(hostapi)
        except Exception:
            self._orig_name = device if isinstance(device, str) else None

    def _find_original_index(self) -> int | None:
        if self._orig_name is None:
            return None
        for dev in list_audio_devices():
            if int(dev.get("max_input_channels", 0) or 0) <= 0:
                continue
            if self._orig_hostapi is not None and dev.get("hostapi") != self._orig_hostapi:
                continue
            if _same_device_name(str(dev.get("name", "")), self._orig_name):
                return int(dev["index"])
        return None

    def _open_input(
        self, *, original_only: bool = False, skip_original: bool = False, default_name: str | None = None
    ) -> tuple[Any, str, bool] | None:
        """Open an input stream on the best available device.

        Order: the configured device (by name), then the current default input.
        With nothing configured the default *is* the original. ``skip_original``
        goes straight to the default input (a switch-back that just failed must
        not retry the same device). Returns
        ``(stream, label, is_original)`` or None, leaving the register count
        exactly as it was on failure. Caller holds ``self._lock``.
        ``default_name`` selects the live OS default even if another open stream
        prevents PortAudio from refreshing its cached default index.
        """
        sd = _import_sounddevice()
        _reinit_portaudio_and_register(sd)
        stream = None
        try:
            target: tuple[int | None, str, bool] | None = None
            index = None if skip_original else self._find_original_index()
            if default_name is not None:
                for dev in list_audio_devices():
                    if self._orig_hostapi is not None and dev.get("hostapi") != self._orig_hostapi:
                        continue
                    if int(dev.get("max_input_channels", 0) or 0) > 0 and _same_device_name(
                        str(dev.get("name", "")), default_name
                    ):
                        target = (int(dev["index"]), default_name, True)
                        break
                if target is None:
                    raise RuntimeError(f"OS default microphone is not available to PortAudio: {default_name}")
            elif index is not None:
                target = (index, self._orig_name or "default", True)
            elif self._orig_name is None and not skip_original:
                default = get_default_input_device()
                target = (
                    None if default is None else int(default["index"]),
                    "default" if default is None else str(default["name"]),
                    True,
                )
            elif not original_only:
                default = get_default_input_device()
                target = (
                    None if default is None else int(default["index"]),
                    "default" if default is None else str(default["name"]),
                    False,
                )
            if target is None:
                _unregister_stream()
                return None
            device, label, is_original = target
            stream = sd.InputStream(
                samplerate=self._config.sample_rate,
                channels=self._config.channels,
                dtype=self._config.dtype,
                blocksize=self._config.chunk_size,
                callback=self._callback,
                device=device,
            )
            stream.start()
        except Exception:
            logger.warning("MicStream could not open an input device.", exc_info=True)
            if stream is not None:
                self._close_stream(stream)
            else:
                _unregister_stream()
            return None
        return stream, label, is_original

    # -- watchdog ----------------------------------------------------------

    def _watchdog_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                self._watchdog_step()
            except Exception:
                logger.warning("Mic watchdog step failed; will retry.", exc_info=True)
            self._stop_event.wait(self._watchdog_poll_s)

    def _fill_to_clock(self, now: float) -> None:
        with self._fill_lock:
            missing = self._expected_chunks(now) - self._delivered
            if missing > 0:
                self._queue_silence(missing)

    def _watchdog_step(self) -> None:
        """One watchdog pass. Never raises; runs only on the watchdog thread."""
        with self._lock:
            if not self._started or self._stop_event.is_set() or self._last_block_at is None:
                return
            now = self._clock()
            if self._outage_since is not None:
                self._fill_to_clock(now)
                if now >= self._next_reopen_at:
                    self._try_reopen(now)
                return
            if now - self._last_block_at > self._stall_threshold_s:
                self._handle_loss(now)
            elif self._on_fallback and now >= self._next_switchback_at:
                self._try_switch_back(now)
            elif sys.platform == "darwin" and self._resolved_device is None:
                self._follow_default(now)

    def _follow_default(self, now: float) -> None:
        if now < self._next_default_probe_at:
            return
        self._next_default_probe_at = now + MIC_DEFAULT_DEBOUNCE_S
        name = _live_default_input_name()
        if name is None or _same_device_name(name, self.device_label):
            self._pending_default = None
            return
        if name != self._pending_default:
            self._pending_default = name
            self._default_since = now
            return
        if now - self._default_since < MIC_DEFAULT_DEBOUNCE_S:
            return
        # A newly joined device may be invisible until re-enumeration. Keep the
        # working mic if another stream currently prevents a safe refresh.
        if _active_portaudio_stream_count() > 1 and not any(
            int(dev.get("max_input_channels", 0) or 0) > 0
            and (self._orig_hostapi is None or dev.get("hostapi") == self._orig_hostapi)
            and _same_device_name(str(dev.get("name", "")), name)
            for dev in list_audio_devices()
        ):
            return
        self._pending_default = None
        self._outage_since = now
        old = self._stream
        self._stream = None
        if old is not None:
            self._close_stream(old)
        self._health.mark_detached(f"mic:{self.device_label} switching default")
        self._fill_to_clock(self._clock())
        self._try_reopen(now, default_name=name)

    def _handle_loss(self, now: float) -> None:
        lost_label = self.device_label
        logger.warning(
            "Mic device lost: device=%s no audio for %.1fs. Reopening.",
            lost_label,
            now - (self._last_block_at or now),
        )
        self._outage_since = self._last_block_at
        stream = self._stream
        self._stream = None
        if stream is not None:
            self._close_stream(stream)
        self._health.mark_detached(f"mic:{lost_label} lost")
        self._fill_to_clock(now)
        self._try_reopen(now)

    def _install(self, stream: Any, label: str, is_original: bool, now: float) -> None:
        if self._stop_event.is_set():
            self._close_stream(stream)
            return
        self._stream = stream
        self._label = label
        self._on_fallback = not is_original
        self._last_block_at = now
        self._next_switchback_at = now + self._switchback_interval_s
        self._health.mark_attached(f"mic:{label}")

    def _try_reopen(self, now: float, *, default_name: str | None = None) -> None:
        self._next_reopen_at = now + self._reopen_interval_s
        self._pad_next_block = True
        opened = self._open_input(original_only=False, default_name=default_name)
        self._fill_to_clock(self._clock())
        if opened is None:
            return
        old_label = self.device_label
        stream, label, is_original = opened
        outage_s = self._clock() - (self._outage_since if self._outage_since is not None else now)
        self._outage_since = None
        self._pending_default = None
        self._install(stream, label, is_original, self._clock())
        logger.warning(
            "Mic device reopened: %s -> %s after %.1fs outage%s.",
            old_label,
            label,
            outage_s,
            "" if is_original else " (fallback)",
        )

    def _try_switch_back(self, now: float) -> None:
        self._next_switchback_at = now + self._switchback_interval_s
        live = _live_input_names()
        if live is None or self._orig_name is None:
            return
        if not any(_same_device_name(name, self._orig_name) for name in live):
            return
        fallback_label = self.device_label
        old = self._stream
        self._stream = None
        if old is not None:
            self._close_stream(old)
        opened = self._open_input(original_only=True)
        if opened is None:
            # Never lose the current microphone: put a fallback back.
            opened = self._open_input(skip_original=True)
            if opened is None:
                self._outage_since = now
                self._health.mark_detached(f"mic:{fallback_label} lost")
                self._next_reopen_at = now + self._reopen_interval_s
                return
            self._install(*opened, now)
            return
        self._install(*opened, now)
        logger.info("Mic switched back to original device: %s -> %s.", fallback_label, opened[1])


SYSTEM_CATCHUP_THRESHOLD_S = 1.0
SYSTEM_STALL_THRESHOLD_S = 2.0
SYSTEM_WATCHDOG_POLL_S = 0.25
SYSTEM_RESTART_BACKOFF_S = 1.0
SYSTEM_RESTART_BACKOFF_MAX_S = 30.0


class _TrackClock:
    """Keeps a macOS system-audio track on the wall clock while its tap is detached.

    AudioTee and BlackHole push chunks into a queue only while they deliver. A
    gap leaves the recorded system track shorter than the microphone track and
    shifts every later word. This counts delivered chunks (real and silence)
    against the time since the first real chunk, so a watchdog can top the
    queue up at real-time pace during an outage and the first real chunk after
    it can close what is left. Silence is only ever produced after a real chunk
    has arrived: a tap that never delivered keeps reporting its setup failure.
    """

    def __init__(self, config: AudioConfig, out_queue: queue.Queue[np.ndarray], clock: Callable[[], float]) -> None:
        self._config = config
        self._queue = out_queue
        self._clock = clock
        self.chunk_s = config.chunk_size / config.sample_rate
        self.lock = threading.Lock()
        self._t0: float | None = None
        self._delivered = 0
        self._last_chunk_at: float | None = None
        self._outage_since: float | None = None
        self._template: tuple[tuple[int, ...], Any] | None = None

    def reset(self) -> None:
        with self.lock:
            self._t0 = None
            self._delivered = 0
            self._last_chunk_at = None
            self._outage_since = None
            self._template = None

    @property
    def delivering(self) -> bool:
        """True once a real chunk has arrived; nothing is filled before that."""
        return self._t0 is not None

    @property
    def in_outage(self) -> bool:
        return self._outage_since is not None

    def silent_for(self, now: float) -> float:
        last = self._last_chunk_at
        return 0.0 if last is None else now - last

    def _expected(self, now: float) -> int:
        if self._t0 is None:
            return 0
        return int((now - self._t0) / self.chunk_s + 1e-9)

    def _put_silence(self, count: int) -> None:
        shape, dtype = self._template or (
            (self._config.chunk_size, self._config.channels),
            self._config.dtype,
        )
        for _ in range(count):
            _drop_oldest_and_put(self._queue, np.zeros(shape, dtype=dtype))
        self._delivered += count

    def push(self, frame: np.ndarray, catchup_threshold_s: float) -> tuple[int, float | None]:
        """Queue one real chunk. Returns ``(chunks padded before it, outage length)``.

        The outage length is not None only for the chunk that ends an outage.
        """
        now = self._clock()
        with self.lock:
            self._last_chunk_at = now
            if self._t0 is None:
                # This chunk is the first one of the track.
                self._t0 = now - self.chunk_s
            self._template = (frame.shape, frame.dtype)
            missing = self._expected(now) - self._delivered - 1
            outage_s: float | None = None
            if self._outage_since is not None:
                outage_s = now - self._outage_since
                self._outage_since = None
                pad = missing if missing > 0 else 0
            else:
                pad = missing if missing * self.chunk_s > catchup_threshold_s else 0
            if pad:
                self._put_silence(pad)
            _drop_oldest_and_put(self._queue, frame)
            self._delivered += 1
        return pad, outage_s

    def begin_outage(self) -> bool:
        """Mark the tap as detached since its last real chunk. False when not applicable."""
        with self.lock:
            if self._t0 is None or self._outage_since is not None:
                return False
            self._outage_since = self._last_chunk_at
            return True

    def fill(self, now: float) -> int:
        """During an outage, bring the delivered count up to the clock."""
        with self.lock:
            if self._outage_since is None:
                return 0
            missing = self._expected(now) - self._delivered
            if missing > 0:
                self._put_silence(missing)
                return missing
            return 0


class AudioTeeStream:
    def __init__(
        self,
        config: AudioConfig,
        *,
        queue_maxsize: int = 100,
        tap_all: bool = False,
        exclude_processes: tuple[str, ...] | None = None,
        on_warning: Callable[[dict[str, Any]], None] | None = None,
        catchup_threshold_s: float = SYSTEM_CATCHUP_THRESHOLD_S,
        stall_threshold_s: float = SYSTEM_STALL_THRESHOLD_S,
        watchdog_poll_s: float = SYSTEM_WATCHDOG_POLL_S,
        restart_backoff_s: float = SYSTEM_RESTART_BACKOFF_S,
        restart_backoff_max_s: float = SYSTEM_RESTART_BACKOFF_MAX_S,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._config = config
        # tap_all taps every process' system output instead of a single target
        # process. That is what a video call needs: the far side plays through
        # the system mix regardless of which app (Chrome/Zoom/FaceTime) hosts it,
        # so the tap follows the whole system mix and skips target-process
        # resolution entirely.
        self._tap_all = tap_all
        # Process names that must be excluded from the tap. This is resolved to
        # PIDs at tap-start (and can be re-resolved on restart) so the exclusion
        # is effective at the moment AudioTee opens the tap, not at an earlier
        # point-in-time guard check.
        self._exclude_processes = exclude_processes or ()
        self._on_warning = on_warning
        self._queue: queue.Queue[np.ndarray] = queue.Queue(maxsize=queue_maxsize)
        self._proc: subprocess.Popen[bytes] | None = None
        self._stop_event = threading.Event()
        self._reader_thread: threading.Thread | None = None
        self._stderr_thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._chunks_received = 0
        self._degraded = False
        self._setup_failure_emitted = False
        self._stderr_lines: list[str] = []
        self._stderr_lock = threading.Lock()
        self._health = TapHealthTracker()
        self._clock = clock
        self._track = _TrackClock(config, self._queue, clock)
        self._catchup_threshold_s = catchup_threshold_s
        self._stall_threshold_s = stall_threshold_s
        self._watchdog_poll_s = watchdog_poll_s
        self._restart_backoff_s = restart_backoff_s
        self._restart_backoff_max_s = restart_backoff_max_s
        self._backoff_s = restart_backoff_s
        self._next_restart_at = 0.0
        # Set by the stdout reader when the subprocess exited after delivering
        # audio; consumed by the watchdog, which restarts it.
        self._needs_restart = False
        self._restarting = False
        # Separate from _stop_event: that one ends a single subprocess run and is
        # also set by reattach(); this one ends the watchdog for good.
        self._watchdog_stop = threading.Event()
        self._watchdog: threading.Thread | None = None

    @property
    def chunks_received(self) -> int:
        return self._chunks_received

    @property
    def device_label(self) -> str:
        if self._tap_all:
            return "audiotee:all"
        return f"audiotee:{self._config.target_process or 'unknown'}"

    def tap_health(self) -> TapHealth:
        """Report whether this tap is attached, and whether audio is flowing.

        This is the seam that tells "the tap never opened" apart from "the tap
        is open and the source is silent". Both used to look identical from
        outside the stream: ``_degraded`` was private and only consulted during
        ``start()``, and ``chunks_received`` counted frames without ever looking
        at what was inside them.
        """

        return self._health.snapshot()

    def start(self) -> None:
        """Start the AudioTee tap, either whole-system (tap_all) or targeted.

        In targeted mode the configured target process is resolved to a PID and
        passed via ``--include-processes``. In tap_all mode that resolution is
        skipped and AudioTee taps every process' system output, which is what a
        video call needs regardless of which app hosts it.

        Startup failures (missing binary, no target process, target process not
        running) do not raise: they log an error, emit an actionable
        audio_warning, and leave the stream in a degraded (silent) state,
        matching CallTapStream. A raised exception here would propagate uncaught
        out of the background AudioBufferer/DirectWhisperEngine task with no
        dashboard warning -- exactly the "cryptic error" / silent-failure mode
        this fixes.
        """

        with self._lock:
            if self._proc is not None:
                return
            self._track.reset()
            self._needs_restart = False
            self._backoff_s = self._restart_backoff_s
            self._next_restart_at = 0.0
            self._launch()

    def _launch(self) -> None:
        """Spawn the AudioTee subprocess and its reader threads. Caller holds ``_lock``."""

        if not os.path.exists(self._config.audiotee_path):
            self._fail_start(
                t("audio.binary_missing", path=self._config.audiotee_path),
                t("audio.detail_binary_missing"),
            )
            return

        chunk_duration_s = self._config.chunk_size / float(self._config.sample_rate)
        args = [
            self._config.audiotee_path,
            "--sample-rate",
            str(self._config.sample_rate),
            "--chunk-duration",
            str(chunk_duration_s),
        ]

        if not self._tap_all:
            if not self._config.target_process:
                self._fail_start(
                    t("audio.no_target_process"),
                    t("audio.detail_no_target_process"),
                )
                return

            pid = _find_pid(self._config.target_process)
            if pid is None:
                self._fail_start(
                    t("audio.target_gone", process=self._config.target_process),
                    t("audio.detail_target_not_found", process=self._config.target_process),
                )
                return

            args += ["--include-processes", str(pid)]

        excluded_pids = self._resolve_excluded_pids()
        if excluded_pids:
            # AudioTee expects space-separated PIDs as distinct argv tokens
            # (`--exclude-processes 1234 5678`); a comma-joined single value
            # ("1234,5678") is rejected with "Invalid value" and aborts the
            # whole tap. Spread each PID as its own argument.
            args += ["--exclude-processes", *(str(pid) for pid in sorted(excluded_pids))]

        self._stop_event.clear()
        try:
            proc = subprocess.Popen(
                args,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                bufsize=0,
            )
        except OSError:
            self._fail_start(
                t("audio.start_failed", path=self._config.audiotee_path),
                t("audio.detail_subprocess_start_failed"),
            )
            return

        if proc.stdout is None or proc.stderr is None:
            self._fail_start(
                t("audio.no_pipes"),
                t("audio.detail_no_pipes"),
            )
            return

        self._proc = proc
        # From here the tap is attached: the subprocess is running and its
        # stdout is ours. Whether audio actually flows through it is a
        # separate question, answered by tap_health() rather than by this
        # branch -- that separation is the whole point.
        self._health.mark_attached(self.device_label)

        # Start the stderr drainer before the stdout reader: an immediate
        # setup failure makes stdout hit EOF right away, and
        # _maybe_emit_setup_failure() (called from the stdout thread) joins
        # this thread to pick up its diagnostic output. Starting it first
        # guarantees self._stderr_thread is already set by then.
        self._stderr_thread = threading.Thread(target=self._drain_stderr_loop, name="audiotee-stderr", daemon=True)
        self._stderr_thread.start()

        self._reader_thread = threading.Thread(target=self._read_stdout_loop, name="audiotee-stdout", daemon=True)
        self._reader_thread.start()
        self._ensure_watchdog()

    def _read_stdout_loop(self) -> None:
        assert self._proc is not None
        assert self._proc.stdout is not None

        # AudioTee emits raw PCM to stdout. With `--sample-rate`, it commonly uses int16 output.
        input_dtype = np.dtype("int16")
        sample_bytes = input_dtype.itemsize
        bytes_per_chunk = self._config.chunk_size * self._config.channels * sample_bytes

        buffer = bytearray()

        while not self._stop_event.is_set():
            chunk = self._proc.stdout.read(bytes_per_chunk)
            if not chunk:
                self._handle_stdout_eof()
                break
            buffer.extend(chunk)
            if len(buffer) < bytes_per_chunk:
                continue

            raw = bytes(buffer[:bytes_per_chunk])
            del buffer[:bytes_per_chunk]

            frame = np.frombuffer(raw, dtype=input_dtype).reshape((-1, self._config.channels))
            # The signal measurement is always taken on the normalized float32
            # view, whatever dtype the consumer asked for: an int16 frame would
            # sit thousands of times above a float32 silence floor and make every
            # tap look like it is carrying audio.
            normalized = frame.astype(np.float32) / 32768.0

            if self._config.dtype == "float32":
                frame = normalized
            else:
                frame = frame.astype(np.dtype(self._config.dtype))

            self._chunks_received += 1
            if self._health.observe(normalized):
                logger.info(
                    "AudioTee tap carrying signal: target=%s first audible frame after %s chunks.",
                    self.device_label,
                    self._chunks_received,
                )
            padded, outage_s = self._track.push(frame, self._catchup_threshold_s)
            if outage_s is not None:
                self._on_tap_recovered(outage_s)
            elif padded:
                logger.info(
                    "AudioTee tap caught up after a gap: target=%s filled %.1fs with silence.",
                    self.device_label,
                    padded * self._track.chunk_s,
                )

    def _on_tap_recovered(self, outage_s: float) -> None:
        logger.info(
            "AudioTee tap re-attached: %s after %.1fs of silence filled.",
            self.device_label,
            outage_s,
        )
        self._backoff_s = self._restart_backoff_s
        self._needs_restart = False
        self._setup_failure_emitted = False
        self._degraded = False
        self._health.mark_attached(self.device_label)

    def _drain_stderr_loop(self) -> None:
        assert self._proc is not None
        assert self._proc.stderr is not None

        while not self._stop_event.is_set():
            data = self._proc.stderr.readline()
            if not data:
                break
            text = data.decode("utf-8", "replace").strip()
            if not text:
                continue
            # Logged as well as buffered. The ring below is only ever read when
            # the subprocess dies, so a tap that keeps running while its device
            # or route changes underneath it discarded every line AudioTee wrote
            # about it. That is why nothing in data/ explained the 2026-09-10
            # call, and why the log now carries the tap's own account of it.
            logger.info("AudioTee: %s", text)
            with self._stderr_lock:
                self._stderr_lines.append(text)
                if len(self._stderr_lines) > 20:
                    self._stderr_lines.pop(0)

    def _handle_stdout_eof(self) -> None:
        """React to the AudioTee subprocess closing its stdout.

        Two very different facts share this one code path, and until now only
        the first was ever reported:

        * The subprocess exited **before delivering any audio** -- a failed tap
          setup. Handled by ``_maybe_emit_setup_failure``.
        * The subprocess exited **after** delivering audio -- the tap was
          working and is now gone mid-call. That produced no warning at all,
          because the setup-failure path deliberately skips any stream that
          once delivered a chunk. From the operator's seat it looked exactly
          like a room that had gone quiet.

        A requested ``stop()`` sets ``_stop_event`` first, so neither case fires
        on an orderly shutdown.
        """

        if self._stop_event.is_set():
            return
        if self._chunks_received > 0:
            self._needs_restart = True
            self._handle_unexpected_detach()
            return
        self._maybe_emit_setup_failure()

    def _handle_unexpected_detach(self) -> None:
        """Report a tap that delivered audio and then died on its own."""

        if self._track.begin_outage():
            logger.warning(
                "AudioTee tap lost: target=%s subprocess exited after %s chunks; filling silence to the clock.",
                self.device_label,
                self._chunks_received,
            )
        if self._setup_failure_emitted:
            return
        self._setup_failure_emitted = True
        with self._stderr_lock:
            diagnostic = " | ".join(self._stderr_lines[-3:])
        self._health.mark_detached(diagnostic or t("audio.detail_subprocess_stopped"), already_warned=True)
        self._degraded = True
        detail = f" (audiotee: {diagnostic})" if diagnostic else ""
        self._emit_warning(
            t("audio.tap_stopped", device=self.device_label, frames=self._chunks_received, detail=detail)
        )

    def _fail_start(self, message: str, detail: str) -> None:
        """Record and report a tap that never attached."""

        if self._restarting:
            # A retry of a tap that already worked: one warning went out when it
            # was lost, so the backoff loop must not repeat it every attempt.
            logger.warning("AudioTee restart failed: %s", message)
        else:
            self._emit_warning(message)
        self._degraded = True
        self._health.mark_attach_failed(detail)

    def _maybe_emit_setup_failure(self) -> None:
        """Warn once when the subprocess exits before delivering any audio.

        A requested stop() sets _stop_event before the stdout pipe closes, so
        this only fires for an *unrequested* early exit -- the signature of a
        failed Core Audio process-tap setup (most commonly a missing
        process-tap permission, occasionally a target process that exited
        between PID-resolution and tap creation).

        The stdout and stderr pipes both close once the subprocess exits, so
        the stderr-draining thread should already be finished or finishing by
        the time this runs; a short join guards against the remaining
        thread-scheduling race so the diagnostic text is reliably captured
        before the warning is built.
        """

        if self._stop_event.is_set() or self._chunks_received > 0 or self._setup_failure_emitted:
            return
        self._setup_failure_emitted = True
        stderr_thread = self._stderr_thread
        if stderr_thread is not None and stderr_thread is not threading.current_thread():
            stderr_thread.join(timeout=0.5)
        with self._stderr_lock:
            diagnostic = " | ".join(self._stderr_lines[-3:])
        if self._tap_all:
            process_label = t("audio.all_processes")
        else:
            process_label = self._config.target_process or t("audio.unknown_process")
        self._health.mark_attach_failed(diagnostic or t("audio.detail_subprocess_stopped_early"))
        self._degraded = True
        self._emit_warning(_audiotee_setup_failure_message(process_label, diagnostic))

    def _resolve_excluded_pids(self) -> set[int]:
        """Resolve the current PIDs of any processes that must be excluded.

        Resolving at tap-start (and on every restart) closes the TOCTOU window
        between the telephony guard and the actual Core Audio tap: a process
        that was not running when the guard ran will still be excluded when the
        tap opens.
        """

        pids: set[int] = set()
        for name in self._exclude_processes:
            pid = _find_pid(name)
            if pid is not None:
                pids.add(pid)
        return pids

    def _emit_warning(self, message: str) -> None:
        logger.error("AudioTee: %s", message)
        if self._on_warning is None:
            return
        try:
            self._on_warning({"type": "audio_warning", "stream": "prospect", "message": message})
        except Exception:
            logger.warning("on_warning callback raised for AudioTee tap", exc_info=True)

    def reattach(self) -> None:
        """Force a clean stop/start cycle: the fix for a tap that is attached
        but delivers nothing except digital silence (``ATTACHED_SIGNAL_LOST``).

        That state has no dying subprocess to react to -- the tap is still
        open, it just stopped carrying anything real, most likely because
        macOS moved the audio route out from under it. ``start()`` already
        re-resolves the target process from scratch on every call, which is
        exactly what a route change needs. Safe to call while attached: it
        does not raise, matching every other public method on this stream.
        """

        logger.info("Reattaching AudioTee tap (%s): stopping and restarting.", self.device_label)
        with self._lock:
            if self._track.begin_outage():
                logger.warning(
                    "AudioTee tap lost: target=%s detached for reattach; filling silence to the clock.",
                    self.device_label,
                )
            self._terminate_proc()
            self._setup_failure_emitted = False
            self._needs_restart = False
            self._launch()
            # A spawn that fails here is retried by the watchdog with backoff.
            self._needs_restart = self._proc is None

    def stop(self) -> None:
        self._watchdog_stop.set()
        watchdog = self._watchdog
        if watchdog is not None and watchdog is not threading.current_thread():
            watchdog.join(timeout=5.0)
        with self._lock:
            self._watchdog = None
            self._terminate_proc()
            self._needs_restart = False

    def _terminate_proc(self) -> None:
        """Stop the subprocess and its reader threads. Caller holds ``_lock``."""

        if self._proc is None:
            return

        proc = self._proc
        self._stop_event.set()
        try:
            proc.terminate()
        except ProcessLookupError:
            pass

        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            proc.wait(timeout=5)
        finally:
            self._proc = None

        if self._reader_thread is not None:
            self._reader_thread.join(timeout=1)
            self._reader_thread = None
        if self._stderr_thread is not None:
            self._stderr_thread.join(timeout=1)
            self._stderr_thread = None

        # Close the subprocess pipes after the reader threads have stopped
        # so the stdout/stderr fds are released promptly instead of lingering
        # until garbage collection.
        for pipe in (proc.stdout, proc.stderr):
            if pipe is not None:
                try:
                    pipe.close()
                except OSError:
                    pass

    # -- watchdog ----------------------------------------------------------

    def _ensure_watchdog(self) -> None:
        """Start the clock watchdog once per run. Caller holds ``_lock``."""

        if self._watchdog is not None and self._watchdog.is_alive():
            return
        self._watchdog_stop = threading.Event()
        self._watchdog = threading.Thread(target=self._watchdog_loop, name="audiotee-watchdog", daemon=True)
        self._watchdog.start()

    def _watchdog_loop(self) -> None:
        stop = self._watchdog_stop
        while not stop.is_set():
            try:
                self._watchdog_step()
            except Exception:
                logger.warning("AudioTee watchdog step failed; will retry.", exc_info=True)
            stop.wait(self._watchdog_poll_s)

    def _watchdog_step(self) -> None:
        """One watchdog pass: fill silence to the clock, restart a dead subprocess.

        Filling never waits on ``_lock``, so a slow stop/start cannot stall the
        silence. Only the restart needs the lock, and is skipped when it is busy.
        """

        if self._watchdog_stop.is_set() or not self._track.delivering:
            return
        now = self._clock()
        if not self._track.in_outage and self._track.silent_for(now) > self._stall_threshold_s:
            if self._track.begin_outage():
                logger.warning(
                    "AudioTee tap lost: target=%s no audio for %.1fs; filling silence to the clock.",
                    self.device_label,
                    self._track.silent_for(now),
                )
        self._track.fill(now)
        if not self._needs_restart or now < self._next_restart_at:
            return
        if not self._lock.acquire(blocking=False):
            return
        try:
            if self._watchdog_stop.is_set() or not self._needs_restart:
                return
            self._next_restart_at = now + self._backoff_s
            self._backoff_s = min(self._backoff_s * 2, self._restart_backoff_max_s)
            logger.info("Restarting AudioTee tap (%s).", self.device_label)
            self._terminate_proc()
            self._needs_restart = False
            self._restarting = True
            try:
                self._launch()
            finally:
                self._restarting = False
            if self._proc is None:
                # The subprocess could not even be spawned: try again after the backoff.
                self._needs_restart = True
        finally:
            self._lock.release()

    def read(self) -> np.ndarray | None:
        try:
            return self._queue.get_nowait()
        except queue.Empty:
            return None


async def check_streams_liveness(
    streams_and_labels: list[tuple[AudioStream, str]],
    broadcast_warning: Callable[[dict[str, Any]], Awaitable[None]],
    *,
    timeout: float = 2.0,
) -> list[str]:
    """Warn when an opened stream delivers no audio within ``timeout`` seconds.

    After stream-open, each stream is expected to push chunks continuously
    regardless of model warmup. A stream that reports zero chunks after the
    timeout points at a dead/stale device (e.g. a Bluetooth profile flap). For
    each silent stream a structured ``audio_warning`` event is broadcast on the
    coaching channel so the dashboard can surface it. This never raises and never
    hard-fails the call: live streams keep running.

    Returns the list of stream labels that were flagged as silent.
    """

    await asyncio.sleep(timeout)

    silent: list[str] = []
    for stream, label in streams_and_labels:
        received = getattr(stream, "chunks_received", None)
        if not isinstance(received, int) or received > 0:
            continue
        device_label = getattr(stream, "device_label", "unknown")
        # Same symptom, two causes that need opposite responses. Without the
        # attach state this warning blamed the microphone even when the real
        # answer was "the tap never opened", which is how an hour goes into
        # debugging a tap that was never broken.
        health = stream_tap_health(stream)
        reason = describe_silent_stream(label, device_label, health)
        tap_state = "unknown" if health is None else health.state.value
        logger.warning(
            "Stream silent/dead: device=%s stream=%s tap=%s",
            device_label,
            label,
            tap_state,
        )
        silent.append(label)
        try:
            await broadcast_warning(
                {
                    "type": "audio_warning",
                    "stream": label,
                    "tap_state": tap_state,
                    "message": reason,
                }
            )
        except Exception:
            logger.warning("Failed to broadcast audio_warning for stream=%s", label, exc_info=True)
    return silent


def build_calltap_prospect(
    config: AudioConfig,
    feature_policy: FeaturePolicy,
    *,
    on_warning: Callable[[dict[str, Any]], None] | None = None,
) -> AudioStream | None:
    """The phone-call prospect stream, or ``None`` when the licence refuses it.

    The one place that checks ``FEATURE_CALLTAP``: a refusal warns (log and
    ``on_warning``) and returns ``None`` so each caller picks its own fallback.
    """
    from oncue.auth.feature_policy import FEATURE_CALLTAP

    if not feature_policy.allows(FEATURE_CALLTAP):
        message = t("audio.calltap_needs_pro")
        logger.warning("%s", message)
        if on_warning is not None:
            on_warning({"type": "audio_warning", "stream": "prospect", "message": message})
        return None
    from .calltap import CallTapStream

    return CallTapStream(config, on_warning=on_warning)


class DualAudioCapture:
    def __init__(self, config: AudioConfig, *, feature_policy: FeaturePolicy | None = None) -> None:
        self._config = config
        if feature_policy is None:
            from oncue.auth.feature_policy import get_feature_policy

            feature_policy = get_feature_policy()
        self._feature_policy = feature_policy

    def create(
        self,
        *,
        on_warning: Callable[[dict[str, Any]], None] | None = None,
    ) -> tuple[AudioStream, AudioStream | None]:
        # The factory is the authoritative platform-normalization point:
        # direct AudioConfig() callers (RecorderEngine, wizard/meter.py, tests)
        # may pass a macOS/Windows-specific capture_method or prospect_source
        # straight through, so both are re-normalized here -- before the
        # entitlement branch and before the capture_method branches -- rather
        # than trusting whatever the env-level loaders already computed.
        capture_method = normalize_capture_method(self._config.capture_method, platform=sys.platform)
        prospect_source = resolve_prospect_source(self._config.prospect_source, None, platform=sys.platform)

        if capture_method == "replay":
            # Replay a recorded session through the live pipeline: both
            # streams come from WAV files, no mic or meeting app is touched.
            # Branches before MicStream construction so replay mode never
            # initialises PortAudio.
            return self._create_replay_streams()

        mic: AudioStream = MicStream(self._config, device=self._config.mic_device)

        # prospect_source takes precedence for the prospect/system stream. When
        # set to audiotee_call the prospect audio comes from the telephony
        # process-tap regardless of capture_method, so a phone call can be
        # captured even with the default audiotee/mic self-stream setup.
        if prospect_source == "audiotee_call":
            calltap = build_calltap_prospect(self._config, self._feature_policy, on_warning=on_warning)
            if calltap is None:
                from .blackhole import BlackHoleStream

                return mic, BlackHoleStream(self._config)
            return mic, calltap

        if capture_method == "mic":
            return mic, None
        if capture_method == "audiotee":
            # tap_all: capture the whole system output mix natively via AudioTee
            # (no BlackHole, no Multi-Output, no output switching). Meeting audio
            # (Google Meet-in-Chrome, Teams, Zoom) is rendered by helper subprocesses,
            # so a single-process name tap misses it. The free tier still excludes the
            # telephony daemon (avconferenced) so phone calls stay a Pro feature.
            from .telephony_guard import get_telephony_tap_guard

            guard = get_telephony_tap_guard()
            system: AudioStream = AudioTeeStream(
                self._config,
                tap_all=True,
                exclude_processes=guard.excluded_telephony_processes(),
                on_warning=on_warning,
            )
            return mic, system
        if capture_method == "blackhole":
            from .blackhole import BlackHoleStream

            system = BlackHoleStream(self._config)
            return mic, system
        if capture_method == "wasapi":
            from .wasapi_process import build_windows_prospect_stream

            return mic, build_windows_prospect_stream(self._config, on_warning=on_warning)

        raise ValueError(f"Unsupported capture_method: {capture_method}")

    def _create_replay_streams(self) -> tuple[AudioStream, AudioStream]:
        """Build the (self, prospect) stream pair for capture_method="replay".

        Both streams replay a recorded session directory (self.wav = the rep,
        prospect.wav = the prospect) through ReplayAudioStream in paced mode,
        so the recording plays through the same live pipeline (transcription,
        detection, dashboard) at REPLAY_SPEED x real-time without touching
        audio hardware. Raises a clear error when the directory or WAVs are
        missing instead of failing later with an obscure wave/open traceback.
        """
        from .replay import ReplayAudioStream

        session_dir = (self._config.replay_session_dir or "").strip()
        if not session_dir:
            raise ValueError(
                "AUDIO_CAPTURE_METHOD=replay requires REPLAY_SESSION_DIR to point at a "
                "recorded session directory (e.g. data/sessions/<id>/) containing "
                "self.wav and prospect.wav."
            )
        base = Path(session_dir).expanduser()
        self_wav = base / "self.wav"
        prospect_wav = base / "prospect.wav"
        missing = [str(p) for p in (self_wav, prospect_wav) if not p.is_file()]
        if not base.is_dir() or missing:
            raise FileNotFoundError(
                "Replay session not found or incomplete: expected 16 kHz mono WAVs at "
                f"{self_wav} and {prospect_wav} (missing: {', '.join(missing) if missing else base}). "
                "Record a call first (RECORD_AUDIO=true) or point REPLAY_SESSION_DIR at an "
                "existing data/sessions/<id>/ directory."
            )
        speed = max(0.1, self._config.replay_speed)
        logger.info(
            "Replay capture: session=%s speed=%.1fx (self=%s, prospect=%s)",
            base,
            speed,
            self_wav.name,
            prospect_wav.name,
        )
        self_stream: AudioStream = ReplayAudioStream(
            self_wav,
            chunk_size_frames=self._config.chunk_size,
            speed_multiplier=speed,
            paced=True,
        )
        prospect_stream: AudioStream = ReplayAudioStream(
            prospect_wav,
            chunk_size_frames=self._config.chunk_size,
            speed_multiplier=speed,
            paced=True,
        )
        return self_stream, prospect_stream
