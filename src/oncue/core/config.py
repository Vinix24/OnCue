"""Configuration loading helpers and dataclasses."""

from __future__ import annotations

import logging
import math
import os
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv

from oncue.core import i18n, lang_router
from oncue.core.model_download import model_path
from oncue.core.paths import is_packaged_app, resolve_app_path, resolve_app_resource
from oncue.core.privacy_gate import validate_privacy

_ALLOWED_PRESETS = frozenset({"sales", "coach", "recruitment", "acquisitie"})

_UI_LABEL_ROLES = frozenset({"self", "prospect"})
_UI_LABEL_MAX_LENGTH = 40


def validate_ui_labels(ui_labels: object) -> dict[str, str] | None:
    """Return the speaker labels a call preset sends, or raise ``ValueError`` for a malformed value.

    ``None`` means "the call preset names no roles of its own" and passes through. An empty
    mapping is a statement too (neutral labels), so it stays an empty mapping. Only the roles
    ``self`` and ``prospect`` are accepted, each a short string: the labels end up in a
    Markdown file the operator shares.
    """
    if ui_labels is None:
        return None
    if not isinstance(ui_labels, dict):
        raise ValueError("ui_labels must be an object")
    cleaned: dict[str, str] = {}
    for role, label in ui_labels.items():
        if role not in _UI_LABEL_ROLES:
            raise ValueError(f"ui_labels role must be one of: {sorted(_UI_LABEL_ROLES)}")
        if not isinstance(label, str) or "\n" in label or len(label.strip()) > _UI_LABEL_MAX_LENGTH:
            raise ValueError(
                f"ui_labels.{role} must be a single-line string of at most {_UI_LABEL_MAX_LENGTH} characters"
            )
        cleaned[role] = label.strip()
    return cleaned


# Local Ollama models run cold in up to ~70s and warm in 15-50s (vs. hosted providers that
# reply in 1-3s). The hosted-provider default LLM_TIMEOUT_MS (7000ms) silently times out
# every local summary before the model can finish, which looks like "the model is broken"
# when it is actually just slower hardware. Enforced as a hard floor in
# ``DetectorConfig.__post_init__`` so it applies no matter how the config was built
# (``from_env``, direct construction, or ``dataclasses.replace`` via ``with_overrides``).
_OLLAMA_TIMEOUT_FLOOR_MS = 90_000


def load_env(path: str | Path = "") -> bool:
    """Load environment variables from a .env file if it exists.

    In a packaged app the location resolves inside the writable app-support
    directory so the bundle works regardless of the current working directory.
    In dev the legacy behaviour is preserved: a relative path is interpreted
    relative to the current working directory (matches python-dotenv's default).
    """
    if not path:
        dotenv_path = resolve_app_path(".env") if is_packaged_app() else Path(".env")
    else:
        dotenv_path = Path(path)
        if not dotenv_path.is_absolute() and is_packaged_app():
            dotenv_path = resolve_app_path(dotenv_path)
    return load_dotenv(dotenv_path=dotenv_path, override=False)


def env(name: str, default: str | None = None) -> str | None:
    return os.getenv(name, default)


def user_call_language() -> str:
    """The language the user chose for their calls; empty means "detect automatically".

    Only ``CALL_LANGUAGE_SOURCE=user`` is a choice. A value written by the app language
    (``app``) or by an old template (no marker) is not.
    """
    if (os.getenv("CALL_LANGUAGE_SOURCE") or "").strip().lower() != "user":
        return ""
    return (os.getenv("CALL_LANGUAGE") or "").strip().lower()


SUPPORTED_CALL_LANGUAGES = frozenset({"en", "nl", "de"})
_FALLBACK_CALL_LANGUAGE = "nl"


def configured_call_language() -> str:
    """The fixed live language: the user's choice, else DEFAULT_CALL_LANGUAGE. Never the UI language.

    A DEFAULT_CALL_LANGUAGE that is unset or not a supported language means Dutch.
    """
    return user_call_language() or default_call_language()


def default_call_language() -> str:
    """``DEFAULT_CALL_LANGUAGE`` when supported, else Dutch."""
    default = (os.getenv("DEFAULT_CALL_LANGUAGE") or "").strip().lower()
    return default if default in SUPPORTED_CALL_LANGUAGES else _FALLBACK_CALL_LANGUAGE


def env_int(name: str, default: int | None = None) -> int | None:
    value = os.getenv(name)
    if value is None:
        return default
    try:
        return int(value)
    except ValueError as exc:
        raise ValueError(f"Invalid int for {name}: {value}") from exc


def env_float(name: str, default: float | None = None) -> float | None:
    value = os.getenv(name)
    if value is None:
        return default
    try:
        return float(value)
    except ValueError as exc:
        raise ValueError(f"Invalid float for {name}: {value}") from exc


def env_bool(name: str, default: bool | None = None) -> bool | None:
    value = os.getenv(name)
    if value is None:
        return default
    normalized = value.strip().lower()
    if normalized in {"1", "true", "yes", "y", "on"}:
        return True
    if normalized in {"0", "false", "no", "n", "off"}:
        return False
    raise ValueError(f"Invalid bool for {name}: {value}")


def load_yaml(path: str | Path) -> dict[str, Any]:
    """Load a YAML file and return its contents as a dict."""
    yaml_path = Path(path)
    with yaml_path.open("r", encoding="utf-8") as handle:
        data = yaml.safe_load(handle)
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ValueError(f"YAML root must be a mapping: {yaml_path}")
    return data


@dataclass(frozen=True)
class TalkTimeConfig:
    rolling_window_seconds: int = 120
    monologue_warning_seconds: int = 76
    discovery_target_self: float = 0.35
    pitch_target_self: float = 0.65
    closing_target_self: float = 0.45
    ratio_amber_threshold: float = 0.05
    ratio_red_threshold: float = 0.10
    coaching_update_interval_ms: int = 5000
    percentage_update_interval_ms: int = 15000
    talk_time_heartbeat_ms: int = 1000
    vad_positive_threshold_self: float = 0.5
    vad_negative_threshold_self: float = 0.35
    vad_positive_threshold_prospect: float = 0.62
    vad_negative_threshold_prospect: float = 0.45
    vad_min_rms_self: float = 0.004
    vad_min_rms_prospect: float = 0.008
    vad_debounce_ms: int = 300
    single_stream_speaker_default: str = "prospect"

    @classmethod
    def from_env(cls) -> TalkTimeConfig:
        return cls(
            rolling_window_seconds=env_int("ROLLING_WINDOW_SECONDS", 120) or 120,
            monologue_warning_seconds=env_int("MONOLOGUE_WARNING_SECONDS", 76) or 76,
            discovery_target_self=env_float("DISCOVERY_TARGET_SELF", 0.35) or 0.35,
            pitch_target_self=env_float("PITCH_TARGET_SELF", 0.65) or 0.65,
            closing_target_self=env_float("CLOSING_TARGET_SELF", 0.45) or 0.45,
            ratio_amber_threshold=env_float("RATIO_AMBER_THRESHOLD", 0.05) or 0.05,
            ratio_red_threshold=env_float("RATIO_RED_THRESHOLD", 0.10) or 0.10,
            coaching_update_interval_ms=env_int("COACHING_UPDATE_INTERVAL_MS", 5000) or 5000,
            percentage_update_interval_ms=env_int("PERCENTAGE_UPDATE_INTERVAL_MS", 15000) or 15000,
            talk_time_heartbeat_ms=env_int("TALK_TIME_HEARTBEAT_MS", 1000) or 1000,
            vad_positive_threshold_self=env_float("VAD_POSITIVE_THRESHOLD_SELF", 0.5) or 0.5,
            vad_negative_threshold_self=env_float("VAD_NEGATIVE_THRESHOLD_SELF", 0.35) or 0.35,
            vad_positive_threshold_prospect=env_float("VAD_POSITIVE_THRESHOLD_PROSPECT", 0.62) or 0.62,
            vad_negative_threshold_prospect=env_float("VAD_NEGATIVE_THRESHOLD_PROSPECT", 0.45) or 0.45,
            vad_min_rms_self=env_float("VAD_MIN_RMS_SELF", 0.004) or 0.004,
            vad_min_rms_prospect=env_float("VAD_MIN_RMS_PROSPECT", 0.008) or 0.008,
            vad_debounce_ms=env_int("VAD_DEBOUNCE_MS", 300) or 300,
            single_stream_speaker_default=(env("SINGLE_STREAM_SPEAKER_DEFAULT", "prospect") or "prospect")
            .strip()
            .lower(),
        )


def _whisper_cpp_model_path(backend: str, model: str) -> str:
    """The whisper.cpp model file.

    WHISPER_CPP_MODEL_PATH wins. The packaged app uses the model it downloaded into
    user data. Otherwise the ggml file for the WHISPER_MODEL alias, resolved
    only when whisper.cpp is the selected backend, so an mlx repo id never has to be an
    alias; an unknown alias on whisper.cpp still fails fast.
    """
    explicit = env("WHISPER_CPP_MODEL_PATH")
    if explicit:
        return explicit
    if is_packaged_app() or backend.strip().lower() not in {"whisper.cpp", "whisper_cpp"}:
        return str(model_path())
    # Lazy import: the backends package imports this module.
    from oncue.modules.transcriber.backends.model_names import resolve_ggml_filename

    return str(resolve_app_resource(f"vendor/whisper.cpp/models/{resolve_ggml_filename(model)}"))


SILENT_TRACK_PEAK_DBFS_DEFAULT = -60.0


def silent_track_peak_dbfs() -> float:
    """``TRANSCRIBE_SILENT_TRACK_PEAK_DBFS``: a recorded track peaking below this is not transcribed.

    Blank means the default. So does anything that is not a finite level of at
    most 0 dBFS, with a warning: a positive value would silence every track.
    """
    raw = (os.getenv("TRANSCRIBE_SILENT_TRACK_PEAK_DBFS") or "").strip()
    if not raw:
        return SILENT_TRACK_PEAK_DBFS_DEFAULT
    try:
        value = float(raw)
    except ValueError:
        value = math.nan
    if math.isfinite(value) and value <= 0:
        return value
    logging.getLogger(__name__).warning(
        "Invalid TRANSCRIBE_SILENT_TRACK_PEAK_DBFS %r; using %s dBFS", raw, SILENT_TRACK_PEAK_DBFS_DEFAULT
    )
    return SILENT_TRACK_PEAK_DBFS_DEFAULT


@dataclass(frozen=True)
class AutoStopConfig:
    """Stop a recording once both tracks stay below their threshold for ``silence_seconds``.

    Thresholds are dBFS on the scale of ``audio.levels.rms_dbfs``: ``prospect_db``
    for the other side's track (system audio), ``self_db`` for the microphone,
    where room noise sits higher. ``silence_seconds`` of 0 or less switches it off.
    """

    silence_seconds: float = 0.0
    prospect_db: float = -50.0
    self_db: float = -40.0

    @property
    def enabled(self) -> bool:
        return self.silence_seconds > 0

    def threshold_db(self, label: str) -> float:
        return self.prospect_db if label == "prospect" else self.self_db

    @classmethod
    def from_env(cls, default_seconds: float = 0.0) -> AutoStopConfig:
        """Read the RECORDER_AUTOSTOP_* values; ``default_seconds`` applies when the window is unset or blank.

        The window is read with an explicit blank check because 0 is a valid
        value (off) and must not fall back to the default like ``or`` would.
        """
        raw = (os.getenv("RECORDER_AUTOSTOP_SILENCE_SECONDS") or "").strip()
        seconds = default_seconds if not raw else env_float("RECORDER_AUTOSTOP_SILENCE_SECONDS", default_seconds)
        prospect = (os.getenv("RECORDER_AUTOSTOP_PROSPECT_DB") or "").strip()
        mic = (os.getenv("RECORDER_AUTOSTOP_SELF_DB") or "").strip()
        return cls(
            silence_seconds=float(seconds),
            prospect_db=env_float("RECORDER_AUTOSTOP_PROSPECT_DB", -50.0) if prospect else -50.0,
            self_db=env_float("RECORDER_AUTOSTOP_SELF_DB", -40.0) if mic else -40.0,
        )


@dataclass(frozen=True)
class ArchiveLimits:
    """Caps for an import archive, checked before anything is extracted (see ``recording_archive``)."""

    max_members: int = 10_000
    max_file_bytes: int = 2 * 1024**3
    max_total_bytes: int = 4 * 1024**3
    max_ratio: int = 200

    @classmethod
    def from_env(cls) -> ArchiveLimits:
        d = cls()
        values = {}
        for key in ("members", "file_bytes", "total_bytes", "ratio"):
            name = f"IMPORT_ARCHIVE_MAX_{key.upper()}"
            if (os.getenv(name) or "").strip():
                values[f"max_{key}"] = env_int(name, getattr(d, f"max_{key}"))
        return cls(**values)


@dataclass(frozen=True)
class TranscriberConfig:
    backend: str = "whisper.cpp"
    model: str = "large-v3-turbo"
    language: str = "en"
    port: int = 8761
    system_port: int = 8761
    whisper_cpp_binary: str = str(resolve_app_resource("vendor/whisper.cpp/build/bin/whisper-cli"))
    whisper_cpp_model_path: str = str(model_path())
    whisper_cpp_threads: int = 4
    whisper_cpp_timeout_s: float = 30.0
    whisper_cpp_server_enabled: bool = True
    whisper_cpp_server_binary: str = str(resolve_app_resource("vendor/whisper.cpp/build/bin/whisper-server"))
    whisper_cpp_server_host: str = "127.0.0.1"
    whisper_cpp_server_port: int = 0
    whisper_cpp_server_startup_timeout_s: float = 60.0
    max_buffer_seconds: float = 4.0
    max_buffer_hard_seconds: float = 7.0
    silence_gap_seconds: float = 1.0
    min_segment_seconds: float = 1.2
    long_silence_escape_seconds: float = 2.5
    pre_roll_ms: int = 500
    hangover_ms: int = 250
    turn_backchannel_guard_ms: int = 700
    eager_warmup: bool = False
    single_stream_speaker_default: str = "prospect"
    shared_queue_enabled: bool = True
    queue_max_size: int = 32
    self_priority: str = "low"
    transcribe_self_live: bool = False
    vocabulary_config: str = lang_router.route_vocabulary_config(i18n.DEFAULT_LANGUAGE)
    vocabulary_enabled: bool = True
    vocabulary_initial_prompt: str | None = None

    @classmethod
    def from_env(cls) -> TranscriberConfig:
        # Transcription-vocabulary/biasing config follows the spoken language
        # (the one that sets the Whisper language), not the UI LANGUAGE.
        spoken_language = (env("WHISPER_LANGUAGE") or configured_call_language()).strip().lower()
        default_vocabulary_config = lang_router.route_vocabulary_config(spoken_language)
        mic_port = env_int("WHISPER_PORT_MIC", env_int("WHISPER_PORT", 8761)) or 8761
        system_port = (
            env_int(
                "WHISPER_PORT_SYSTEM",
                env_int("WHISPER_PORT_MIC", env_int("WHISPER_PORT", 8761)),
            )
            or 8761
        )
        model = env("WHISPER_MODEL", "large-v3-turbo") or "large-v3-turbo"
        backend = env("WHISPER_BACKEND", "whisper.cpp") or "whisper.cpp"
        return cls(
            backend=backend,
            model=model,
            language=spoken_language,
            port=mic_port,
            system_port=system_port,
            whisper_cpp_binary=env(
                "WHISPER_CPP_BINARY",
                str(resolve_app_resource("vendor/whisper.cpp/build/bin/whisper-cli")),
            )
            or str(resolve_app_resource("vendor/whisper.cpp/build/bin/whisper-cli")),
            whisper_cpp_model_path=_whisper_cpp_model_path(backend, model),
            whisper_cpp_threads=env_int("WHISPER_CPP_THREADS", 4) or 4,
            whisper_cpp_timeout_s=env_float("WHISPER_CPP_TIMEOUT_S", 30.0) or 30.0,
            whisper_cpp_server_enabled=bool(env_bool("WHISPER_CPP_SERVER_ENABLED", True)),
            whisper_cpp_server_binary=env(
                "WHISPER_CPP_SERVER_BINARY",
                str(resolve_app_resource("vendor/whisper.cpp/build/bin/whisper-server")),
            )
            or str(resolve_app_resource("vendor/whisper.cpp/build/bin/whisper-server")),
            whisper_cpp_server_host=env("WHISPER_CPP_SERVER_HOST", "127.0.0.1") or "127.0.0.1",
            whisper_cpp_server_port=env_int("WHISPER_CPP_SERVER_PORT", 0) or 0,
            whisper_cpp_server_startup_timeout_s=env_float("WHISPER_CPP_SERVER_STARTUP_TIMEOUT_S", 60.0) or 60.0,
            max_buffer_seconds=env_float("WHISPER_MAX_BUFFER_SECONDS", 4.0) or 4.0,
            max_buffer_hard_seconds=env_float("WHISPER_MAX_BUFFER_HARD_SECONDS", 7.0) or 7.0,
            silence_gap_seconds=env_float("WHISPER_SILENCE_GAP_SECONDS", 1.0) or 1.0,
            min_segment_seconds=env_float("WHISPER_MIN_SEGMENT_SECONDS", 1.2) or 1.2,
            long_silence_escape_seconds=env_float("WHISPER_LONG_SILENCE_ESCAPE_SECONDS", 2.5) or 2.5,
            pre_roll_ms=env_int("WHISPER_PRE_ROLL_MS", 500) or 500,
            hangover_ms=env_int("WHISPER_HANGOVER_MS", 250) or 250,
            turn_backchannel_guard_ms=env_int("WHISPER_TURN_BACKCHANNEL_GUARD_MS", 700) or 700,
            eager_warmup=bool(env_bool("WHISPER_EAGER_WARMUP", False)),
            single_stream_speaker_default=(env("SINGLE_STREAM_SPEAKER_DEFAULT", "prospect") or "prospect")
            .strip()
            .lower(),
            shared_queue_enabled=bool(env_bool("TRANSCRIBER_SHARED_QUEUE", True)),
            queue_max_size=env_int("TRANSCRIBER_QUEUE_MAX_SIZE", 32) or 32,
            self_priority=(env("TRANSCRIBER_SELF_PRIORITY", "low") or "low").strip().lower(),
            transcribe_self_live=bool(env_bool("TRANSCRIBE_SELF_LIVE", False)),
            vocabulary_config=env("WHISPER_VOCABULARY_CONFIG", default_vocabulary_config) or default_vocabulary_config,
            vocabulary_enabled=bool(env_bool("WHISPER_VOCABULARY_ENABLED", True)),
            vocabulary_initial_prompt=env("WHISPER_VOCABULARY_INITIAL_PROMPT"),
        )


@dataclass(frozen=True)
class DetectorConfig:
    llm_provider: str = "none"
    llm_model: str = "anthropic/claude-haiku-4.5"
    llm_temperature: float = 0.1
    llm_timeout_ms: int = 7000
    llm_streaming: bool = True
    llm_prompt_cache: bool = True
    embedding_model: str = "paraphrase-multilingual-MiniLM-L12-v2"
    confidence_threshold_high: float = 0.85
    confidence_threshold_low: float = 0.50
    debounce_seconds: int = 45
    auto_phase_detection: bool = False
    pain_points_config: str = str(resolve_app_resource("config/pain_points.yaml"))
    objections_config: str = str(resolve_app_resource("config/objections.yaml"))
    opportunities_config: str = str(resolve_app_resource("config/opportunities.yaml"))
    negatives_config: str = str(resolve_app_resource("config/negatives.yaml"))
    objection_responses_config: str = str(resolve_app_resource("config/objection_responses.yaml"))
    opportunity_responses_config: str = str(resolve_app_resource("config/opportunity_responses.yaml"))
    include_opportunities: bool = True
    include_negatives: bool = True
    enable_objection_detection: bool = True
    enable_suggestions: bool = True
    enable_summary: bool = True
    enable_script_tracking: bool = True
    script_tracking_config: str = "config/scripts/default.yaml"
    only_classify_prospect: bool = True
    call_language: str = "en"
    sliding_window_size: int = 5
    min_chunks_to_classify: int = 3
    classification_debounce_seconds: float = 5.0
    preset_name: str = "sales"
    # llm-routering-per-taak: this conversation's privacy ceiling (``local``/``tenant``/
    # ``public``, or None for no ceiling), carried from ``CallConfig.privacy`` (klant.yaml)
    # so ``core.llm_routing.resolve_llm`` can refuse every task whose provider exceeds it.
    # Never read from the environment: it is a per-call value, not an install setting.
    privacy: str | None = None
    client_slug: str | None = None

    def __post_init__(self) -> None:
        if self.llm_provider.strip().lower() == "ollama" and self.llm_timeout_ms < _OLLAMA_TIMEOUT_FLOOR_MS:
            object.__setattr__(self, "llm_timeout_ms", _OLLAMA_TIMEOUT_FLOOR_MS)
        object.__setattr__(self, "privacy", validate_privacy(self.privacy))

    @classmethod
    def from_env(cls) -> DetectorConfig:
        only_classify = env_bool("ONLY_CLASSIFY_PROSPECT", True)
        if only_classify is None:
            only_classify = True
        auto_phase_detection = env_bool("AUTO_PHASE_DETECTION", False)
        if auto_phase_detection is None:
            auto_phase_detection = False
        enable_objection_detection = env_bool("ENABLE_OBJECTION_DETECTION", True)
        if enable_objection_detection is None:
            enable_objection_detection = True
        enable_suggestions = env_bool("ENABLE_SUGGESTIONS", True)
        if enable_suggestions is None:
            enable_suggestions = True
        enable_summary = env_bool("ENABLE_SUMMARY", True)
        if enable_summary is None:
            enable_summary = True
        enable_script_tracking = env_bool("ENABLE_SCRIPT_TRACKING", True)
        if enable_script_tracking is None:
            enable_script_tracking = True
        llm_streaming = env_bool("LLM_STREAMING", True)
        if llm_streaming is None:
            llm_streaming = True
        return cls(
            llm_provider=env("LLM_PROVIDER", "none") or "none",
            llm_model=env("LLM_MODEL", "anthropic/claude-haiku-4.5") or "anthropic/claude-haiku-4.5",
            llm_temperature=env_float("LLM_TEMPERATURE", 0.1) or 0.1,
            llm_timeout_ms=env_int("LLM_TIMEOUT_MS", 7000) or 7000,
            llm_streaming=llm_streaming,
            llm_prompt_cache=bool(env_bool("LLM_PROMPT_CACHE", True)),
            embedding_model=env("EMBEDDING_MODEL", "paraphrase-multilingual-MiniLM-L12-v2")
            or "paraphrase-multilingual-MiniLM-L12-v2",
            confidence_threshold_high=(
                env_float("CONFIDENCE_THRESHOLD_HIGH", 0.85)
                if env_float("CONFIDENCE_THRESHOLD_HIGH", 0.85) is not None
                else 0.85
            ),
            confidence_threshold_low=(
                env_float("CONFIDENCE_THRESHOLD_LOW", 0.50)
                if env_float("CONFIDENCE_THRESHOLD_LOW", 0.50) is not None
                else 0.50
            ),
            debounce_seconds=env_int("DEBOUNCE_SECONDS", 45) or 45,
            auto_phase_detection=auto_phase_detection,
            pain_points_config=env("PAIN_POINTS_CONFIG", str(resolve_app_resource("config/pain_points.yaml")))
            or str(resolve_app_resource("config/pain_points.yaml")),
            objections_config=env("OBJECTIONS_CONFIG", str(resolve_app_resource("config/objections.yaml")))
            or str(resolve_app_resource("config/objections.yaml")),
            opportunities_config=env("OPPORTUNITIES_CONFIG", str(resolve_app_resource("config/opportunities.yaml")))
            or str(resolve_app_resource("config/opportunities.yaml")),
            negatives_config=env("NEGATIVES_CONFIG", str(resolve_app_resource("config/negatives.yaml")))
            or str(resolve_app_resource("config/negatives.yaml")),
            objection_responses_config=env(
                "OBJECTION_RESPONSES_CONFIG", str(resolve_app_resource("config/objection_responses.yaml"))
            )
            or str(resolve_app_resource("config/objection_responses.yaml")),
            opportunity_responses_config=env(
                "OPPORTUNITY_RESPONSES_CONFIG", str(resolve_app_resource("config/opportunity_responses.yaml"))
            )
            or str(resolve_app_resource("config/opportunity_responses.yaml")),
            include_opportunities=env_bool("INCLUDE_OPPORTUNITIES", True) or False,
            include_negatives=env_bool("INCLUDE_NEGATIVES", True) or False,
            enable_objection_detection=enable_objection_detection,
            enable_suggestions=enable_suggestions,
            enable_summary=enable_summary,
            enable_script_tracking=enable_script_tracking,
            script_tracking_config=env("SCRIPT_TRACKING_CONFIG", "config/scripts/default.yaml")
            or "config/scripts/default.yaml",
            only_classify_prospect=only_classify,
            call_language=configured_call_language(),
            sliding_window_size=env_int("DETECTOR_WINDOW_SIZE", 5) or 5,
            min_chunks_to_classify=env_int("DETECTOR_MIN_CHUNKS", 3) or 3,
            classification_debounce_seconds=env_float("DETECTOR_DEBOUNCE_S", 5.0) or 5.0,
            preset_name=(env("PRESET", "sales") or "sales").strip().lower(),
        )


@dataclass(frozen=True)
class InsightConfig:
    """Track 3 (deep insight lane): minutes-latency, full-transcript analysis.

    Deliberately separate from ``DetectorConfig``: the deep lane runs its own
    provider/model (``INSIGHT_PROVIDER``/``INSIGHT_MODEL``, falling back to the
    detector's provider/model when unset) so an operator can keep the fast
    detector local while routing the deep lane to a frontier/BYO-tenant
    destination, per the privacy/cloud spectrum in ``docs/ARCHITECTURE_BOUNDARIES.md``.
    """

    enabled: bool = False
    interval_seconds: int = 90
    llm_provider: str | None = None
    llm_model: str | None = None
    llm_timeout_ms: int = 60_000
    max_context_chars: int = 16_000
    max_calls_per_session: int = 30
    reasoning_budget: int = 8192
    entity_trigger_enabled: bool = True
    negative_feedback_limit: int = 20
    # PR-D4: persistent seller profile ("what I already know, what I sell, my
    # method") and per-client dossier (opt-in earlier transcripts of the same
    # customer) -- both loaded into the deep-lane system prompt alongside the
    # prep docs above. See core/profile_docs.py and
    # core/context_docs.py::load_client_dossier.
    profile_enabled: bool = True
    profile_max_chars: int = 4_000
    dossier_max_chars: int = 8_000
    dossier_auto_save: bool = False

    @classmethod
    def from_env(cls) -> InsightConfig:
        return cls(
            enabled=bool(env_bool("INSIGHT_ENABLED", False)),
            interval_seconds=env_int("INSIGHT_INTERVAL_S", 90) or 90,
            llm_provider=env("INSIGHT_PROVIDER") or None,
            llm_model=env("INSIGHT_MODEL") or None,
            llm_timeout_ms=env_int("INSIGHT_LLM_TIMEOUT_MS", 60_000) or 60_000,
            max_context_chars=env_int("INSIGHT_MAX_CONTEXT_CHARS", 16_000) or 16_000,
            max_calls_per_session=env_int("INSIGHT_MAX_CALLS_PER_SESSION", 30) or 30,
            reasoning_budget=env_int("INSIGHT_REASONING_BUDGET", 8192) or 8192,
            entity_trigger_enabled=bool(env_bool("INSIGHT_ENTITY_TRIGGER_ENABLED", True)),
            negative_feedback_limit=env_int("INSIGHT_NEGATIVE_FEEDBACK_LIMIT", 20) or 20,
            profile_enabled=bool(env_bool("PROFILE_ENABLED", True)),
            profile_max_chars=env_int("INSIGHT_PROFILE_MAX_CHARS", 4_000) or 4_000,
            dossier_max_chars=env_int("INSIGHT_DOSSIER_MAX_CHARS", 8_000) or 8_000,
            dossier_auto_save=bool(env_bool("DOSSIER_AUTO_SAVE", False)),
        )


@dataclass(frozen=True)
class MCPBridgeConfig:
    """MCP server bridge (JSON-RPC over stdio, host-agnostic).

    Connects to the local hub as an authenticated WebSocket client and exposes
    three read-only tools to an MCP host (session brief, transcript,
    detections) plus one write-back tool, ``push_insight``, that lets the host
    publish its own insights onto the local ``insights`` channel. Pro-tier,
    off by default.
    """

    enabled: bool = False
    ws_host: str = "127.0.0.1"
    ws_port: int = 8760
    max_pushed_insights_per_session: int = 50

    @classmethod
    def from_env(cls) -> MCPBridgeConfig:
        return cls(
            enabled=bool(env_bool("MCP_BRIDGE_ENABLED", False)),
            ws_host=env("WS_HUB_HOST", "127.0.0.1") or "127.0.0.1",
            ws_port=env_int("WS_HUB_PORT", 8760) or 8760,
            max_pushed_insights_per_session=(env_int("MCP_BRIDGE_MAX_PUSHED_INSIGHTS_PER_SESSION", 50) or 50),
        )


@dataclass(frozen=True)
class SlidesConfig:
    case_db_type: str = "sqlite"
    case_db_sqlite_path: str = str(resolve_app_path("data/cases.db"))
    case_db_url: str | None = None
    case_db_key: str | None = None
    prospect_industry: str | None = None
    reveal_ws_port: int = 8765
    reveal_transition: str = "slide"
    presentation_path: str = str(resolve_app_resource("presentation/index.html"))
    dynamic_slides: bool = True

    @classmethod
    def from_env(cls) -> SlidesConfig:
        return cls(
            case_db_type=env("CASE_DB_TYPE", "sqlite") or "sqlite",
            case_db_sqlite_path=env("CASE_DB_SQLITE_PATH", str(resolve_app_path("data/cases.db")))
            or str(resolve_app_path("data/cases.db")),
            case_db_url=env("CASE_DB_URL"),
            case_db_key=env("CASE_DB_KEY"),
            prospect_industry=env("PROSPECT_INDUSTRY"),
            reveal_ws_port=env_int("REVEAL_WS_PORT", 8765) or 8765,
            reveal_transition=env("REVEAL_TRANSITION", "slide") or "slide",
            presentation_path=env("PRESENTATION_PATH", str(resolve_app_resource("presentation/index.html")))
            or str(resolve_app_resource("presentation/index.html")),
            dynamic_slides=env_bool("DYNAMIC_SLIDES", True) or False,
        )


@dataclass(frozen=True)
class WebSocketConfig:
    host: str = "127.0.0.1"
    port: int = 8760

    @classmethod
    def from_env(cls) -> WebSocketConfig:
        return cls(
            host=env("WS_HUB_HOST", "127.0.0.1") or "127.0.0.1",
            port=env_int("WS_HUB_PORT", 8760) or 8760,
        )


@dataclass(frozen=True)
class CallConfig:
    screens: int = 2
    enable_talk_time: bool = True
    enable_transcriber: bool = True
    enable_detector: bool = True
    enable_presentation: bool = True
    enable_reports: bool = True
    transcript_backend: str | None = None
    prospect_name: str | None = None
    prospect_company: str | None = None
    prospect_industry: str | None = None
    llm_provider: str | None = None
    llm_model: str | None = None
    preset_name: str | None = None
    context_docs: list[str] = field(default_factory=list)
    call_language: str = "en"
    transcribe_self_live: bool | None = None
    # PR-D4: optional client-dossier link for this session. None means no
    # dossier (the opt-in itself -- a session with no client_slug never loads
    # or saves dossier material). Normalized via
    # core.context_docs.slugify_client_name before it reaches here.
    client_slug: str | None = None
    # klantmap-als-eenheid D2: the selected client's klant.yaml ``aflevering``,
    # server-derived in hub_core.extract_start_call_config. Only "lokaal" is a
    # supported value (core.klant_config validates that); None means no client,
    # or no aflevering set, i.e. the existing global report-delivery-sinks
    # behaviour is unchanged.
    aflevering: str | None = None
    # klantmap-als-eenheid D2 / llm-routering-per-taak: the selected client's klant.yaml
    # ``privacy`` ceiling, server-derived in hub_core.extract_start_call_config. None means
    # no ceiling. An unknown value is refused here (and as a 400 in /api/start-call).
    privacy: str | None = None
    # Speaker names the dashboard's call preset sends for the readable transcript
    # (``config/presets.yaml`` ``ui_labels``). None: the domain preset's labels apply.
    ui_labels: dict[str, str] | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "privacy", validate_privacy(self.privacy))
        object.__setattr__(self, "ui_labels", validate_ui_labels(self.ui_labels))
        if self.screens not in {1, 2}:
            raise ValueError("screens must be 1 or 2")
        if self.screens == 1 and self.enable_presentation:
            object.__setattr__(self, "enable_presentation", False)
        if self.preset_name is not None:
            preset_name = self.preset_name.strip().lower()
            if preset_name not in _ALLOWED_PRESETS:
                raise ValueError(f"preset_name must be one of: {sorted(_ALLOWED_PRESETS)}")
            object.__setattr__(self, "preset_name", preset_name)


@dataclass(frozen=True)
class I18nConfig:
    """Configured product/UI language for the i18n message layer.

    ``language`` selects the user-facing message catalog (``config/i18n/<lang>.yaml``)
    and the coaching-prompt / transcription-vocabulary routing in
    ``oncue.core.lang_router``. Distinct from ``call_language`` /
    ``CALL_LANGUAGE``, which is the spoken language passed to the transcriber and
    detector routes. Missing catalogs and keys fall back to the default language
    (``oncue.core.i18n.DEFAULT_LANGUAGE`` -- the single source of truth,
    never hardcoded here).
    """

    language: str = i18n.DEFAULT_LANGUAGE

    @classmethod
    def from_env(cls) -> I18nConfig:
        return cls(language=(env("LANGUAGE", i18n.DEFAULT_LANGUAGE) or i18n.DEFAULT_LANGUAGE).strip().lower())


def autostart_name_from_browser_title() -> bool:
    """Whether a browser question may be named after the meeting service in its window title (default off)."""

    return bool(env_bool("AUTOSTART_NAME_FROM_BROWSER_TITLE", False))


def calendar_context_enabled() -> bool:
    """Whether calendar items may name a call (default off); a broken value stays off."""
    try:
        return bool(env_bool("CALENDAR_CONTEXT_ENABLED", False))
    except ValueError:
        return False


@dataclass(frozen=True)
class NotetakerConfig:
    """Persistence settings of the notetaker ("Record and transcribe").

    ``keep_audio`` defaults to ``True``: the notetaker keeps its two WAV tracks
    after transcription, exactly as it always did. Set
    ``NOTETAKER_KEEP_AUDIO=false`` to delete the WAVs once ``transcript.md`` has
    been written successfully. This setting is deliberately independent of
    ``RECORD_AUDIO`` (which governs the live copilot route), so switching it does
    not silently delete audio on existing installs.

    ``autostart`` defaults to ``False``: set ``NOTETAKER_AUTOSTART=true`` on
    macOS 14.2+ to let the notetaker ask, while idle, whether to record when a
    listed call app starts using the microphone. ADR-005 point 9 keeps it off
    until the acceptance run on a real Mac has passed.
    """

    keep_audio: bool = True
    autostart: bool = False

    @classmethod
    def from_env(cls) -> NotetakerConfig:
        return cls(
            keep_audio=bool(env_bool("NOTETAKER_KEEP_AUDIO", True)),
            autostart=bool(env_bool("NOTETAKER_AUTOSTART", False)),
        )


DEFAULT_IMPORT_MAX_BYTES = 2 * 1024**3


def import_max_bytes() -> int:
    """``NOTETAKER_IMPORT_MAX_BYTES``, the largest WAV the library imports (default 2 GB); invalid raises ValueError."""
    load_env()
    value = env_int("NOTETAKER_IMPORT_MAX_BYTES", DEFAULT_IMPORT_MAX_BYTES)
    if value is None or value <= 0:
        raise ValueError("NOTETAKER_IMPORT_MAX_BYTES must be a positive integer")
    return value


DEFAULT_TRANSCRIPT_IMPORT_MAX_BYTES = 20 * 1024**2


def transcript_import_max_bytes() -> int:
    """``NOTETAKER_TRANSCRIPT_IMPORT_MAX_BYTES``, the largest transcript imported (default 20 MB); invalid raises."""
    load_env()
    value = env_int("NOTETAKER_TRANSCRIPT_IMPORT_MAX_BYTES", DEFAULT_TRANSCRIPT_IMPORT_MAX_BYTES)
    if value is None or value <= 0:
        raise ValueError("NOTETAKER_TRANSCRIPT_IMPORT_MAX_BYTES must be a positive integer")
    return value


DEFAULT_IMPORT_CONVERT_TIMEOUT_S = 900


def import_convert_timeout_s() -> int:
    """``IMPORT_CONVERT_TIMEOUT_S``, seconds one mp3/m4a conversion may take (default 900); invalid raises."""
    load_env()
    value = env_int("IMPORT_CONVERT_TIMEOUT_S", DEFAULT_IMPORT_CONVERT_TIMEOUT_S)
    if value is None or value <= 0:
        raise ValueError("IMPORT_CONVERT_TIMEOUT_S must be a positive integer")
    return value


@dataclass(frozen=True)
class MeasurementConfig:
    """Privacy-safe launch-funnel measurement toggles.

    Every signal defaults to OFF and every destination is configurable. See
    ``oncue.core.measurement_signals`` for the implementation.
    """

    correction_opt_in: bool = False
    correction_endpoint: str | None = None
    heartbeat_enabled: bool = False
    heartbeat_endpoint: str | None = None
    heartbeat_interval_s: int = 3600
    install_code: str = ""

    @classmethod
    def from_env(cls) -> MeasurementConfig:
        return cls(
            correction_opt_in=bool(env_bool("MEASUREMENT_CORRECTION_OPT_IN", False)),
            correction_endpoint=env("MEASUREMENT_CORRECTION_ENDPOINT"),
            heartbeat_enabled=bool(env_bool("MEASUREMENT_HEARTBEAT_ENABLED", False)),
            heartbeat_endpoint=env("MEASUREMENT_HEARTBEAT_ENDPOINT"),
            heartbeat_interval_s=env_int("MEASUREMENT_HEARTBEAT_INTERVAL_S", 3600) or 3600,
            install_code=env("INSTALL_CODE", "") or "",
        )


@dataclass(frozen=True)
class ReportDeliveryConfig:
    """Customer-configured trigger delivery for the post-call report.

    Both sinks are optional and independent, and both default OFF: a fresh
    install behaves exactly as before (the report only ever lands in the local
    ``data/reports/`` directory ``generator.write_report`` already writes).
    See ``docs/MODULE4.md`` ("Report Delivery") for the full contract and
    ``docs/ARCHITECTURE_BOUNDARIES.md`` for the outbound-class classification.
    """

    directory: str | None = None
    endpoint: str | None = None
    endpoint_timeout_s: float = 10.0
    endpoint_max_attempts: int = 3
    endpoint_retry_backoff_s: float = 2.0

    @classmethod
    def from_env(cls) -> ReportDeliveryConfig:
        return cls(
            directory=env("REPORT_DELIVERY_DIR"),
            endpoint=env("REPORT_DELIVERY_ENDPOINT"),
            endpoint_timeout_s=env_float("REPORT_DELIVERY_TIMEOUT_S", 10.0) or 10.0,
            endpoint_max_attempts=env_int("REPORT_DELIVERY_MAX_ATTEMPTS", 3) or 3,
            endpoint_retry_backoff_s=env_float("REPORT_DELIVERY_RETRY_BACKOFF_S", 2.0) or 2.0,
        )


def blank_to_none(value: Any) -> Any:
    """``None`` for an empty or whitespace-only string, the value otherwise.

    The dashboard sends ``llm: {provider: "", model: ""}`` while its model picker is on
    "Select a model". ``with_overrides`` only skips ``None``, so an empty string would
    overwrite ``LLM_PROVIDER`` from ``.env``; as ``None`` the ``.env`` and code default stand.
    """
    if isinstance(value, str):
        return value.strip() or None
    return value


def with_overrides(config: Any, **overrides: Any) -> Any:
    filtered = {key: value for key, value in overrides.items() if value is not None}
    return replace(config, **filtered)


TRANSCRIPTION_ENGINES: frozenset[str] = frozenset({"direct", "whisper.cpp"})


def load_transcription_engine() -> str:
    """The ``TRANSCRIPTION_ENGINE`` setting: ``direct`` (default) or ``whisper.cpp``."""
    engine = (env("TRANSCRIPTION_ENGINE", "direct") or "direct").strip().lower()
    if engine not in TRANSCRIPTION_ENGINES:
        raise ValueError("TRANSCRIPTION_ENGINE must be 'direct' or 'whisper.cpp'")
    return engine


def live_backend_name(engine: str, config: TranscriberConfig) -> str:
    """The backend name the live transcriber builds: engine ``whisper.cpp`` forces it.

    Single source for the transcriber (``_backend_config``) and the start-call privacy gate,
    so the gate and the runtime cannot disagree about which backend runs.
    """
    return "whisper.cpp" if engine == "whisper.cpp" else config.backend


def payload_transcript_backend(payload: dict[str, Any]) -> str | None:
    """The per-call transcription backend override a start-call payload carries, if any.

    Nested ``transcript.backend`` wins when the key is present (``None`` included, which
    means "no override"), the flat ``transcript_backend`` is the fallback.
    """
    transcript_payload = payload.get("transcript")
    if not isinstance(transcript_payload, dict):
        transcript_payload = {}
    return transcript_payload.get("backend", payload.get("transcript_backend"))


def build_module_configs(call_config: CallConfig) -> dict[str, Any]:
    talk_time = TalkTimeConfig.from_env()
    transcriber = TranscriberConfig.from_env()
    detector = DetectorConfig.from_env()
    insight = InsightConfig.from_env()
    slides = SlidesConfig.from_env()
    websocket = WebSocketConfig.from_env()
    i18n_config = I18nConfig.from_env()

    transcriber = with_overrides(transcriber, backend=call_config.transcript_backend)
    detector = with_overrides(
        detector,
        llm_provider=call_config.llm_provider,
        llm_model=call_config.llm_model,
        call_language=call_config.call_language,
        preset_name=call_config.preset_name,
    )
    # Set unconditionally (not via with_overrides, which skips None): a call without a
    # ceiling must not inherit anything, and every call gets its own fresh DetectorConfig.
    detector = replace(detector, privacy=call_config.privacy, client_slug=call_config.client_slug)
    transcriber = with_overrides(transcriber, language=env("WHISPER_LANGUAGE") or call_config.call_language)
    if not (os.getenv("WHISPER_VOCABULARY_CONFIG") or "").strip():
        # The vocabulary biases Whisper on the language of THIS call; an explicit
        # WHISPER_VOCABULARY_CONFIG in the environment still wins.
        transcriber = replace(
            transcriber,
            vocabulary_config=lang_router.route_vocabulary_config(transcriber.language),
        )
    transcriber = with_overrides(transcriber, transcribe_self_live=call_config.transcribe_self_live)
    slides = with_overrides(slides, prospect_industry=call_config.prospect_industry)

    return {
        "talk_time": talk_time,
        "transcriber": transcriber,
        "detector": detector,
        "insight": insight,
        "slides": slides,
        "websocket": websocket,
        "i18n": i18n_config,
    }
