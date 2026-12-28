"""Summaries in a chosen form for a finished recording: generate, store, list, read.

The library offers three neutral forms per recording (``short``, ``full``, ``actions``),
independent of the conversation presets and next to the report's own summary, which this module
never touches. The prompts and the answer schema of each form live in ``config/summary_forms.yaml``.

The call goes through the ``report`` task of ``core.llm_routing`` and ``LLMClient``: the same
provider, model, timeout, output limit, privacy ceiling and outbound PII policy as the report.
Unlike the post-call enrichment this step is asked for by the user, so it does not fail open: a
model that cannot be reached, a refusal by the ceiling or an answer cut off raises
``SummaryGenerationError`` and writes nothing.

Each result is stored as ``<session>/summaries/<form>.json`` (atomic write). A symlinked
``summaries`` folder or file is refused, like the library refuses other symlinked metadata. The
folder lives inside the session, so trashing, restoring and erasing a session moves or removes it
with the rest.
"""

from __future__ import annotations

import datetime as _dt
import json
import logging
import os
import tempfile
from functools import cache
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field, ValidationError, create_model

from oncue.core.config import DetectorConfig
from oncue.core.paths import resolve_app_resource
from oncue.core.recording_ai_choice import AIChoiceError, read_choice
from oncue.core.recording_library import RecordingLibraryError, read_transcript

logger = logging.getLogger(__name__)

#: The ``core.llm_routing`` task the summaries run on: the report's provider, model and limits.
SUMMARY_TASK = "report"
SUMMARIES_DIR_NAME = "summaries"
FORMS_CONFIG = "config/summary_forms.yaml"
SCHEMA_VERSION = 1


class SummaryError(RecordingLibraryError):
    """Base of every error of this module."""


class UnknownSummaryFormError(SummaryError):
    """The form id is not one of ``config/summary_forms.yaml``."""


class SummaryTranscriptMissingError(SummaryError):
    """The recording has no transcript to summarise."""


class SummaryGenerationError(SummaryError):
    """The model could not produce the summary; nothing was written."""


class SummaryNoServiceError(SummaryError):
    """No AI service is set up for the recording (no own choice and no default): nothing can be summarised."""


class SummaryNotSummarisedError(SummaryError):
    """The recording was started with the choice "None": nothing of it goes to an AI service."""


class SummaryServiceUnavailableError(SummaryError):
    """The AI service chosen for the recording is gone, less private now, or its choice cannot be read."""


class SummaryNotFoundError(SummaryError):
    """The recording has no stored summary in that form."""


class SummaryCorruptError(SummaryError):
    """A stored summary cannot be read or does not match its schema."""


@cache
def _forms_config() -> dict[str, Any]:
    path = resolve_app_resource(FORMS_CONFIG)
    loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    forms = loaded.get("forms") if isinstance(loaded, dict) else None
    if not isinstance(forms, dict) or not forms or loaded.get("version") != SCHEMA_VERSION:
        raise SummaryError(f"{FORMS_CONFIG} has no forms or an unsupported version")
    return loaded


def form_ids() -> list[str]:
    """The form ids the library offers, in the order of the config."""
    return list(_forms_config()["forms"])


def form_label_key(form: str) -> str:
    """The i18n key (section ``library``) of the form's name."""
    return str(_form(form)["label_key"])


def form_fields(form: str) -> list[str]:
    """The field names of a form, in the order of the config."""
    return list(_form(form)["fields"])


def _form(form: str) -> dict[str, Any]:
    forms = _forms_config()["forms"]
    if not isinstance(form, str) or form not in forms:
        raise UnknownSummaryFormError(f"unknown summary form: {form!r}")
    return forms[form]


def _response_model(form: str) -> type[BaseModel]:
    fields: dict[str, Any] = {}
    for name, spec in _form(form)["fields"].items():
        kind = list[str] if spec["type"] == "list" else str
        fields[name] = (kind, Field(description=spec["description"]))
    return create_model(f"Summary_{form}", **fields)


def _system_prompt(form: str, language: str) -> str:
    config = _forms_config()
    names = config.get("languages") or {}
    code = (language or "").strip().lower() or "en"
    opening = str(config["system_prompt"]).format(language=names.get(code, code))
    return f"{opening}\n\n{str(_form(form)['instructions']).strip()}"


def _clean(model: BaseModel) -> dict[str, Any]:
    cleaned: dict[str, Any] = {}
    for name, value in model.model_dump().items():
        if isinstance(value, list):
            cleaned[name] = [item.strip() for item in value if isinstance(item, str) and item.strip()]
        else:
            cleaned[name] = str(value).strip()
    return cleaned


def _summaries_dir(session_dir: Path) -> Path:
    return session_dir / SUMMARIES_DIR_NAME


def _refuse_symlinked(directory: Path) -> None:
    if directory.is_symlink():
        raise SummaryError(f"refusing symlinked summaries folder in {directory.parent.name}")


def generate_summary(
    session_dir: Path, form: str, *, detector_config: DetectorConfig | None = None
) -> dict[str, Any]:
    """Generate the summary of ``session_dir`` in ``form``, store it and return the stored document.

    Raises ``UnknownSummaryFormError``, ``SummaryTranscriptMissingError`` (no or empty transcript),
    ``SummaryGenerationError`` (routing, ceiling, model or limit; nothing is written) or
    ``SummaryError`` for a symlinked ``summaries`` folder. Blocking: callers run it off the event loop.
    """
    spec = _form(form)
    session = Path(session_dir).resolve()
    _refuse_symlinked(_summaries_dir(session))
    transcript, _ = read_transcript(session, truncate=False)
    if transcript is None or not transcript.strip():
        raise SummaryTranscriptMissingError(f"recording has no transcript: {session.name}")

    try:
        choice = read_choice(session)
    except AIChoiceError as exc:
        raise SummaryServiceUnavailableError(str(exc)) from exc
    config = detector_config or DetectorConfig.from_env()
    answer, provider, model = _ask_model(session.name, form, transcript, config, choice)
    document = {
        "schema_version": SCHEMA_VERSION,
        "form": form,
        "label_key": spec["label_key"],
        "created_at": _dt.datetime.now(_dt.UTC).isoformat(),
        "provider": provider,
        "model": model,
        "language": config.call_language,
        "fields": _clean(answer),
    }
    _write_summary(session, form, document)
    return document


def ensure_ai_service(session_dir: Path, *, detector_config: DetectorConfig | None = None) -> None:
    """Raise ``SummaryNoServiceError`` when no AI service is available for the recording.

    Resolves the recording's own choice, else the default, exactly as generation does. Only the
    positive finding "the route is provider none" raises; any other problem (unreadable choice,
    unavailable service, privacy ceiling) is left to ``generate_summary``, which reports it with its own reason.
    """
    from oncue.core.llm_routing import resolve_llm

    try:
        choice = read_choice(Path(session_dir).resolve())
    except AIChoiceError:
        return
    if choice is not None and choice["explicit"] and choice["id"] is None:
        return
    try:
        route = resolve_llm(SUMMARY_TASK, detector_config or DetectorConfig.from_env(), recording_choice=choice)
    except Exception:
        return
    if route.provider == "none":
        raise SummaryNoServiceError("no AI service is set up for this recording")


def _ask_model(
    session_id: str, form: str, transcript: str, config: DetectorConfig, choice: dict[str, Any] | None = None
) -> tuple[BaseModel, str, str]:
    from oncue.core.llm_routing import RecordingServiceUnavailableError, build_llm_client, resolve_llm

    if choice is not None and choice["explicit"] and choice["id"] is None:
        raise SummaryNotSummarisedError(f"recording {session_id} was started without an AI service")
    try:
        try:
            route = resolve_llm(SUMMARY_TASK, config, recording_choice=choice)
        except RecordingServiceUnavailableError as exc:
            raise SummaryServiceUnavailableError(str(exc)) from exc
        if route.provider == "none":
            raise SummaryNoServiceError("no AI service is set up: the summary provider is 'none'")
        answer = build_llm_client(route).create(
            model=route.model,
            system_prompt=_system_prompt(form, config.call_language),
            user_text=transcript,
            response_model=_response_model(form),
            temperature=config.llm_temperature,
            allow_local=True,
            max_tokens=route.output_limit(),
        )
    except SummaryError:
        raise
    except Exception as exc:
        logger.warning(
            "Summary %s for session=%s failed (%s: %s); nothing written.", form, session_id, type(exc).__name__, exc
        )
        raise SummaryGenerationError(f"the {form} summary could not be generated: {type(exc).__name__}: {exc}") from exc
    if not isinstance(answer, BaseModel):
        raise SummaryGenerationError(f"the {form} summary could not be generated: the model gave no answer")
    return answer, route.provider, route.model


def _write_summary(session: Path, form: str, document: dict[str, Any]) -> None:
    """Exclusive temp file in the folder, fsync, then an atomic replace of ``<form>.json``."""
    directory = _summaries_dir(session)
    _refuse_symlinked(directory)
    directory.mkdir(exist_ok=True)
    target = directory / f"{form}.json"
    if target.is_symlink():
        raise SummaryError(f"refusing symlinked summary {form}.json in {session.name}")
    payload = json.dumps(document, ensure_ascii=False, indent=2, allow_nan=False)
    fd, tmp_name = tempfile.mkstemp(dir=directory, prefix=f"{form}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, target)
    except BaseException:
        Path(tmp_name).unlink(missing_ok=True)
        raise


def list_summary_forms(session_dir: Path) -> list[str]:
    """The forms that have a stored summary, in the order of the config; a symlinked folder is refused."""
    directory = _summaries_dir(Path(session_dir))
    _refuse_symlinked(directory)
    if not directory.is_dir():
        return []
    return [form for form in form_ids() if (directory / f"{form}.json").is_file()
            and not (directory / f"{form}.json").is_symlink()]


def read_summary(session_dir: Path, form: str) -> dict[str, Any]:
    """The stored summary document.

    Raises ``UnknownSummaryFormError``, ``SummaryNotFoundError`` when there is none, and
    ``SummaryCorruptError`` for a symlink, unreadable JSON, a document of another form or version, or
    fields that do not validate against the form's response model.
    """
    _form(form)
    directory = _summaries_dir(Path(session_dir))
    _refuse_symlinked(directory)
    path = directory / f"{form}.json"
    if path.is_symlink():
        raise SummaryCorruptError(f"refusing symlinked summary {form}.json")
    if not path.is_file():
        raise SummaryNotFoundError(f"no {form} summary for {Path(session_dir).name}")
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise SummaryCorruptError(f"cannot read the {form} summary: {exc}") from exc
    if (
        not isinstance(document, dict)
        or document.get("schema_version") != SCHEMA_VERSION
        or document.get("form") != form
        or not isinstance(document.get("fields"), dict)
    ):
        raise SummaryCorruptError(f"the {form} summary does not match its schema")
    try:
        _response_model(form).model_validate(document["fields"])
    except ValidationError as exc:
        raise SummaryCorruptError(f"the {form} summary fields do not match: {exc.error_count()} errors") from exc
    return document
