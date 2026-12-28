# Models: what runs where and what decides it

Every model OnCue loads or calls, per component: the default, the alternatives the code
supports, the config keys, where the code chooses it, and what was measured. Facts are
checked against the code on `main`; code is named by file and function so the pointers
survive edits. Configuration keys are listed in [CONFIG.md](CONFIG.md) and `.env.example`;
measurements are in [BENCHMARKS.md](BENCHMARKS.md) and [DIARIZATION.md](DIARIZATION.md).

The choice comes from `.env`, a per-call pick in the setup screen, or (in the packaged app) the
file it downloaded. One path measures hardware: the setup wizard's speed check
(`core/setup_speed.py`) may step down to a smaller model on a medium-speed machine; the `.dmg`
app runs that check without allowing a model switch (see "Setup speed check").

## Transcription

| | Live (copilot route) | Post-call (notetaker route) |
|---|---|---|
| Default | whisper.cpp `ggml-large-v3-turbo.bin`, resident `whisper-server` | same backend and model as `.env`; whole-file `whisper-cli -mc 0 -tp 0` |
| Alternatives | `mlx-whisper` (experimental), `parakeet` (parakeet-mlx), `groq` (cloud, opt-in) | the configured `WHISPER_BACKEND`: `whisper.cpp`, `mlx-whisper`, `parakeet` or `groq` |
| Keys | `WHISPER_BACKEND`, `WHISPER_MODEL`, `WHISPER_MODEL_SOURCE`, `WHISPER_CPP_MODEL_PATH`, `WHISPER_CPP_BINARY`, `WHISPER_CPP_SERVER_ENABLED`, `WHISPER_CPP_THREADS`, `TRANSCRIPTION_ENGINE`, `GROQ_API_KEY` | the same `WHISPER_*` keys |
| Chosen in | `create_backend` in `modules/transcriber/backends/__init__.py`; live settings from `_backend_config` in `modules/transcriber/__main__.py` | `_build_backend` in `scripts/record_server.py`; `transcribe_session` in `modules/transcriber/postcall.py` |
| Decided by | `.env`, the per-call backend pick in the setup screen, and the setup speed check's model step-down | `.env` |

Backends:

- **whisper.cpp** (default). Runs a resident `whisper-server` (`WHISPER_CPP_SERVER_ENABLED=true`)
  and falls back to `whisper-cli`. If the binary or the model file is missing, `create_backend`
  falls back to mlx-whisper, but only on Apple Silicon with mlx installed; anywhere else it raises
  `RuntimeError`. When the binary is present and only the GGML model file is missing, the fallback also
  needs the mlx weights in the local Hugging Face cache (otherwise `TranscriberModelNotReadyError`, so
  the model is never downloaded twice). The segmenter cuts speech on VAD: at least `WHISPER_MIN_SEGMENT_SECONDS` (1.2),
  at most `WHISPER_MAX_BUFFER_SECONDS` (4.0), hard cap `WHISPER_MAX_BUFFER_HARD_SECONDS` (7.0).
- **mlx-whisper** (`mlx`). Apple Silicon only, labelled experimental in `.env.example`. The repo
  comes from the `WHISPER_MODEL` alias (`mlx-community/whisper-large-v3-turbo` by default); the live
  path, the notetaker, `scripts/post_process_call.py` and the report re-transcription all resolve it.
- **parakeet** (`parakeet-mlx`). Optional extra, repo `mlx-community/parakeet-tdt-0.6b-v3`. It
  ignores the vocabulary file.
- **groq**. Cloud, opt-in, model `whisper-large-v3-turbo`. Audio leaves the machine, so the privacy
  ceiling treats it as `public`.
- A fine-tuned LoRA adapter (`WHISPER_FINE_TUNED_MODEL_PATH`) is accepted by the mlx backend only.

Language: `WHISPER_LANGUAGE`, unset by default, follows the call language (a chosen `CALL_LANGUAGE`, else `DEFAULT_CALL_LANGUAGE`, default `nl`; `en`, `nl`
and `de` are supported).

Measured: whisper.cpp p50 2.2 to 4.4 s per 3000 ms streamed chunk across model sizes, `q8_0` p50
2.79 s (2026-07-09). See [BENCHMARKS.md](BENCHMARKS.md), "Benchmarks — local model shootout" and its
methodology. That run assumed a fixed 3000 ms chunk, while the live engine now segments on VAD.

### Model names

`WHISPER_MODEL` holds one alias; `MODEL_MAP` in `modules/transcriber/backends/model_names.py` maps it
to an mlx repo and a ggml file: `tiny`, `base`, `medium`, `large-v3-turbo` (default),
`large-v3-turbo-q8_0`, `large-v3`. An unknown alias fails before any download. A full `owner/name`
repo id passes through for mlx only.

`large-v3-turbo-q8_0` is whisper.cpp's 8-bit quantisation of `large-v3-turbo`: whisper.cpp loads
`ggml-large-v3-turbo-q8_0.bin` (the default `scripts/install.ps1` installs), while mlx-whisper has no
such file and uses the plain `mlx-community/whisper-large-v3-turbo` repo. A model file without an
alias (`large-v3-turbo-q5_0`, `medium-q8_0`, `small-q8_0` from `scripts/install.ps1 -Model`, or your
own file) is used through `WHISPER_CPP_MODEL_PATH`, which also wins in the packaged app.

### First-start download

`core/model_download.py` selects a platform spec (identifier, filename, URL, byte length and
SHA-256). macOS keeps `ggml-large-v3-turbo.bin` (1,624,555,275 bytes); Windows uses
`ggml-large-v3-turbo-q8_0.bin` (874,188,075 bytes) at the pinned revision in ADR-012 point 4.
Packaged apps download with resume into `resolve_app_support()/models/`: Application Support
on macOS and normally `%LOCALAPPDATA%/OnCue/models/` on Windows. The Windows payload is
recognized by a validated `oncue-package.json` beside the interpreter, without `sys.frozen`.
`WHISPER_CPP_MODEL_PATH` still overrides this path. `ONCUE_MODEL_URL` replaces the URL; a custom URL is verified only against
`ONCUE_MODEL_SHA256`. `scripts/install.sh` fetches the same file on macOS. `scripts/install.ps1` on
Windows installs `ggml-large-v3-turbo-q8_0.bin` (874,188,075 bytes) by default; its `-Model` parameter
also takes `large-v3-turbo-q5_0`, `large-v3-turbo`, `large-v3`, `medium`, `medium-q8_0`, `small`,
`small-q8_0` and `base`, each with a pinned SHA-256, and it writes `WHISPER_MODEL` and
`WHISPER_CPP_MODEL_PATH` to `.env`. `scripts/install_whisper_model.py` fetches the mlx repo only.

### Setup speed check

`run_speed_check` in `core/setup_speed.py` (called by the setup wizard in
`wizard/detectors.py` and by `scripts/bootstrap.sh` on macOS) transcribes four fixed clips,
`scripts/benchmark_assets/mock_00.wav` to `mock_03.wav`, and computes the real-time factor. Below
`SETUP_SPEED_FAST_MAX_RTF` (0.5) the model stays. Between that and `SETUP_SPEED_SLOW_MIN_RTF` (1.0)
it writes `SETUP_SPEED_MEDIUM_MODEL` (default `base`) to `WHISPER_MODEL` and sets
`WHISPER_MODEL_SOURCE=speed_check`, but only when that model is already present for the configured
backend. Above the slow bound it sets `LIVE_TRANSCRIPTION_TOO_SLOW=true` and the launcher offers the
notetaker. A model the user set by hand (no `WHISPER_MODEL_SOURCE`, `user`, or a value the check did
not write) is kept and only reported. `core/app_speed_check.py` runs the same check in the `.dmg` app
with `can_switch_model=False`: the bundled model never changes, only the live/notetaker route does.

## Voice activity detection

Silero VAD v5 (`silero-vad`), no alternative. Loaded by `load_silero_model` in
`modules/talk_time/vad.py`, used by talk-time, the audio bufferer and the direct transcriber.
Thresholds per stream: `VAD_POSITIVE_THRESHOLD_SELF/_PROSPECT`, `VAD_NEGATIVE_THRESHOLD_*`,
`VAD_MIN_RMS_*`, `VAD_DEBOUNCE_MS`. No measurement in the docs.

## Detection: the embedding model

One sentence-transformers model serves every embedding router: pain points, objections,
opportunities, negatives and the script tracker.

- Default `paraphrase-multilingual-MiniLM-L12-v2` (`sentence-transformers/` is added when the name
  has no `/`). Key `EMBEDDING_MODEL`; any sentence-transformers or Hugging Face model id works.
- Chosen in `DetectorConfig` (`core/config.py`); built by `build_encoder` in
  `modules/detector/router.py`. A model already in the Hugging Face cache loads with
  `local_files_only`; the first start downloads it.
- `CONFIDENCE_THRESHOLD_HIGH` (0.85) and `CONFIDENCE_THRESHOLD_LOW` (0.50): at or above HIGH a
  detection is emitted without an LLM, below LOW it is dropped, in between it goes to the
  `detector_confirm` task (`modules/detector/pipeline.py`).
- With `LLM_PROVIDER=none` (the default) the local pipeline runs on every prospect chunk
  (`modules/detector/__main__.py`). With a provider set, the `window_classifier` LLM task classifies
  windows as well; the objection router and the script tracker stay embedding-based.
- The detector builds the pain-point router, the objection router and, when the tier computes script
  coverage, the script tracker model at start, so the first detection does not wait for a model load.
- Measured: embedding route about 5 ms, 8 of 12 objections on the fast route; free tier with no key,
  first pain point 2.0 s after its transcript event, later ones 7 to 51 ms. See
  [BENCHMARKS.md](BENCHMARKS.md), "Live detection without a key (free tier)".

## Diarization

| | Live (copilot) | Post-call (`scripts/post_process_call.py`) |
|---|---|---|
| Default | off (`DIARIZATION_ENABLED=0`) | `--backend auto` |
| Alternatives | `pyannote/speaker-diarization-3.1` with a Hugging Face token | `sherpa` (pyannote segmentation-3.0 ONNX plus WeSpeaker ResNet34, cluster threshold 0.8; embeddings `eres2net` and `titanet` also exist), `pyannote` |
| Keys | `DIARIZATION_ENABLED`, `HUGGINGFACE_TOKEN`, `DIARIZATION_MIN_SPEAKERS`, `DIARIZATION_MAX_SPEAKERS` | `--backend`, `--num-speakers`, `--cluster-threshold`, `--hf-token`, `HUGGINGFACE_TOKEN`, `HF_TOKEN` |
| Chosen in | `modules/diarizer/factory.py` | `resolve_backend` in `modules/reports/diarize_merge.py`; `modules/reports/diarize_sherpa.py` |

`auto` rule: `--num-speakers` of 2 or less picks sherpa; 3 or more, or unknown, picks pyannote when a
token is found, else sherpa with a warning. Live diarization events are published but not used
(decision 2026-10-27); per-person labels come from the post-call script on a recording. The sherpa
models (tens of MB) download from the sherpa-onnx GitHub releases into the user cache on first use.
Measured: DER 17% (sherpa) against 25-26% (pyannote) on two-person calls; in groups of six or seven
sherpa puts 86 to 100% of talk time in one cluster. See [DIARIZATION.md](DIARIZATION.md), "Two backends".

## LLM, per task

Ten tasks (`TASKS` in `core/llm_routing.py`) each resolve a provider, model, timeout, output limit
and fallback list through `resolve_llm`. The key table is in [CONFIG.md](CONFIG.md), "One model per
task"; this section only says what the defaults are.

- **Provider:** `LLM_PROVIDER` defaults to `none`: no client is built and nothing is sent.
  Offered in setup (`config/llm_models.yaml`), one per privacy tier: `ollama` (local; `qwen2.5:7b`,
  `llama3.2:latest`, `mistral:7b`), `azure` (own tenant; `gpt-4o`, `gpt-4o-mini`), `vertex` (own
  tenant; `gemini-2.5-flash`, `gemini-2.5-pro`) and `openrouter` (the public layer, labelled default;
  `anthropic/claude-haiku-4.5`, `anthropic/claude-sonnet-5`). `openai`, `groq` and `gemini` are still
  accepted in `.env` (`core/llm_client.py`) but not offered.
- **Model:** `LLM_MODEL`; when a provider is set and the model is not, the code uses
  `anthropic/claude-haiku-4.5` (`DetectorConfig`).
- **Which tasks run:** `active_tasks` in `core/llm_routing.py`. `detector_confirm`,
  `window_classifier` and `slides` always; `phase` needs `AUTO_PHASE_DETECTION`; `suggestions`,
  `summary` and `script_tracking` follow `ENABLE_SUGGESTIONS`, `ENABLE_SUMMARY` and
  `ENABLE_SCRIPT_TRACKING`; `insight` needs `INSIGHT_ENABLED` and the deep-insights entitlement;
  `report` and `report_terms` run when the report module runs.
- **Privacy ceiling:** a client's `klant.yaml` ceiling (`local`, `tenant`, `public`) applies per
  conversation. Start-call refuses any active task above it, and the transcription backend counts
  too (`core/privacy_gate.py`). `azure` and `vertex` count as `tenant` only with `TRUST_OWN_TENANT`
  set (`tier_of` in `core/outbound_policy.py`). ADR-009 proposes a profile-to-task matrix; it is Proposed and not
  built, so today every active task runs when its provider passes the ceiling.
- **Timeouts and limits:** `LLM_TIMEOUT_MS` is 7000 for live tasks; `summary` 30 s, `insight` 60 s,
  `report` and `report_terms` 300 s. Output limits run from 128 tokens (`phase`) to 16,384
  (`report`, `report_terms`) (`TASK_DEFAULT_TIMEOUT_MS`, `TASK_DEFAULT_MAX_OUTPUT_TOKENS`).
- **Fallbacks:** on `openrouter` only, `<TASK>_LLM_FALLBACK_MODELS` or `LLM_FALLBACK_MODELS`
  (see CONFIG.md, "OpenRouter fallback models").
- **Vertex:** reads `GCP_PROJECT` and `GCP_LOCATION` (default location `europe-west4`) and uses
  Application Default Credentials. **Azure:** `AZURE_OPENAI_API_KEY`, `AZURE_OPENAI_ENDPOINT`,
  `AZURE_OPENAI_API_VERSION`.

Measured (see [BENCHMARKS.md](BENCHMARKS.md), "Live suggestion latency: OpenRouter against Vertex"):
`anthropic/claude-haiku-4.5` via OpenRouter, median 1.6 s; `gemini-2.5-flash` via Vertex, median 6.2
to 6.4 s. The 300 s report timeout comes from a one-hour call (9,019 words, 200 terms) that Sonnet 5
answered in 54 s.

### Reports and term correction

`report` (summary, overview, keywords, action items) and `report_terms` (post-call term correction)
inherit the conversation's provider and model unless `REPORT_LLM_*` or `REPORT_TERMS_LLM_*` are set;
`report_terms` inherits from `report` first. When both resolve to the same provider and model it is
one call (`modules/reports/enrichment.py`). `REPORT_LLM_PROVIDER=none` switches enrichment off.
`.env.example` recommends `anthropic/claude-sonnet-5` on OpenRouter for `report_terms`; on a
one-hour call it corrected 74% of the contextual cases. That number is not in BENCHMARKS.md.

### Deep-insight lane

Task `insight`, Pro, off by default (`INSIGHT_ENABLED=false`). Keys `INSIGHT_PROVIDER`,
`INSIGHT_MODEL`, `INSIGHT_LLM_TIMEOUT_MS` (60000), `INSIGHT_REASONING_BUDGET` (8192),
`INSIGHT_MAX_CALLS_PER_SESSION` (30); provider and model fall back to the conversation's. Read in
`core/config.py` (`InsightConfig`) and `core/llm_routing.py`; the engine is `modules/insight/engine.py`.
Not measured.

## Not models

The echo filter is text overlap (`core/speaker_bleed.py`), PII redaction is pattern based
(`apply_outbound_pii`), and language detection (`LangRouter`) is a disabled skeleton. The MCP bridge
uses the host's model, not one OnCue picks.

## Known gaps

Stated as they are on `main`; none is promised as fixed here.

- **The `.dmg` app ignores `WHISPER_MODEL`.** `_whisper_cpp_model_path` in `core/config.py` returns
  the Application Support file in a frozen app before it looks at the alias. Only
  `WHISPER_CPP_MODEL_PATH` overrides it. Setting `WHISPER_MODEL` there changes nothing; the app's
  speed check (`core/app_speed_check.py`) also runs with `can_switch_model=False`.
- **The Windows installer's other quantisations have no alias.** `scripts/install.ps1 -Model`
  offers `large-v3-turbo-q5_0`, `medium-q8_0` and `small-q8_0`, which are not in `MODEL_MAP`
  (`modules/transcriber/backends/model_names.py`). They work only through the
  `WHISPER_CPP_MODEL_PATH` the installer writes next to `WHISPER_MODEL`.
- **`postcall.py` docstring** says the notetaker uses Parakeet
  (`modules/transcriber/postcall.py`); it uses the configured backend.
- **The deep-insight lane runs on a local provider in code** (`allow_local=True` in
  `modules/insight/engine.py`), while `ARCHITECTURE_BOUNDARIES.md` says it never does. ADR-009
  records this as open.
