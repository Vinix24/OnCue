# Configuration Panel

OnCue is one server on one port (`WS_HUB_PORT`, default 8760). The library and the recorder
read `.env` and use the `notetaker` preset; they have no setup screen. When Live coach is switched
on, the dashboard setup screen is the way to configure a call before starting modules. It drives
the `start_call` payload sent to the WebSocket hub and overrides `.env` defaults for a single
session. Which model each setting
selects is in [MODELS.md](MODELS.md).

## Setup Screen Overview

- **Screen mode**: Single (one display) or Dual (dashboard + presentation).
- **Module toggles**: Enable or disable individual modules per call.
- **Domain preset**: `preset_name`, the call-type preset (see Presets below).
- **LLM settings**: Provider and model. The pick overrides the conversation's `LLM_PROVIDER` and
  `LLM_MODEL`, so it applies to every task without its own `<TASK>_LLM_*` value.
- **Transcript backend**: whisper.cpp, MLX Whisper or Groq (cloud), for this call.
- **Call medium**: video call or phone; sets `prospect_source`.
- **Client**: a client folder (`/api/v1/clients`). Company and industry come from its `klant.yaml`.
- **Show my own transcript live**: `transcribe_self_live`.
- **Context docs**: Upload files to add extra sales context for detection and reporting.

## Module Toggles

The setup screen exposes these modules:
- `talk_time` (Module 1)
- `transcript` (Module 2)
- `pain_points` (Module 3)
- `presentation` (Reveal.js slide control)
- `post_call_report` (Module 4)

Disabled modules are not started by the orchestrator, and the orchestrator says so:
next to `Enabled modules` it logs a `Disabled modules` line naming each one and where
its value came from (explicit in the `start_call` payload, a legacy top-level flag, or
the default). A disabled `pain_points` additionally produces a warning, because a call
without detection is a copilot that cannot do its main job.

`pain_points` is the AI-detection master switch: it gates pain points, objections,
buying signals and suggestions in one. Three shipped presets set it to `false` on purpose
(`discovery`, `coaching_only`, `notetaker`). The dashboard writes the module checkboxes from a
preset only once on a fresh browser with no stored config; a deliberate preset click or
a restored session always wins, and a call with detection off carries a standing
indicator in the UI. Before 2026-09-05 the first preset was re-applied on every page
load, which silently switched detection off on every reload.

## WebSocket Config Flow

The dashboard `POST`s the setup-screen config to `/api/start-call`. The hub applies it
and broadcasts it to module processes (and the dashboard itself) on `/ws/config`:

```json
{
  "type": "start_call",
  "config": {
    "preset_name": "sales",
    "install_code": "",
    "screen_mode": "dual",
    "modules": {
      "talk_time": true,
      "transcript": true,
      "pain_points": true,
      "presentation": true,
      "post_call_report": true
    },
    "llm": {
      "provider": "openrouter",
      "model": "anthropic/claude-haiku-4.5"
    },
    "transcript": {
      "backend": "whisper.cpp",
      "transcribe_self_live": false
    },
    "prospect_source": "blackhole",
    "context_doc_ids": [],
    "uploads": [],
    "client_slug": null
  }
}
```

The dashboard also sends `ui_labels` (when the call preset sets labels) and `consent` (when
recording consent was given). There is no `prospect` object: the hub derives company, industry,
call terms and the privacy ceiling from the picked client's `klant.yaml`. `prospect_source` is
`blackhole` (the historical name for the system mix) or `audiotee_call` (phone). The model in the
example is the code default when a provider is set without `LLM_MODEL`; the provider itself
defaults to `none`.

To end a session, the dashboard `POST`s to `/api/end-call`; the hub broadcasts on `/ws/config`:

```json
{ "type": "end_call" }
```

## Presets

Presets are loaded from `/api/presets` and can be applied before starting a call.
They map into the same configuration fields as the setup screen.

## Uploads

Context documents are uploaded via `/upload` and passed in `config.uploads` and `config.context_doc_ids`.
These files are appended to the LLM confirmation prompt and the report context.

## Client-specific terms (`klant.yaml`)

`config/transcript_normalization.yaml` is the *global* post-ASR correction
list, loaded for every client. It must never carry a real client, company, or
person name — a name added there would "fix" one client's calls at the cost
of leaking that client's name into every other client's normalization pass,
and it would also end up in the public export (`scripts/export_public.sh`).

A term that only matters for one client (its own company name, a person the
client mentions often, a product name specific to that account) belongs
per-conversation instead, under `termen` in that client folder's
`klant.yaml`:

```yaml
# data/clients/<slug>/klant.yaml -- synthetic example client, not a real one
bedrijf: Wattelaar Turbines B.V.
branche: Industriele aandrijftechniek
contactpersonen:
  - Roos Bergkamp
termen:
  - Wattelaar
  - Bergkamp
  - VWA -> VBA
```

An entry is either a canonical term (`Bergkamp`: near-misses of 5+ characters
are corrected to it) or an exact variant written `bron -> doel` (`VWA -> VBA`:
for short forms that fuzzy matching never touches). A name of two words is written as an exact variant (`Marius Bakker -> Marius Bakkers`), because a bare two-word canonical term is not fuzzy-matched; a common first name such as `Nathan -> n8n` also belongs only here, never in the global list. Per-conversation entries
take precedence over the global list. The list stays in the transcriber
process memory, is cleared when the call ends, and is never logged at INFO or
sent in a payload. The original wording and each replacement go to the local
transcriber log at DEBUG only.

`termen` is validated (max 200 entries, 64 characters each) and passed
through to the transcriber as `config.call_terms` on session start -- see
`src/oncue/core/klant_config.py` for the schema and
`src/oncue/websocket/hub_core.py` for where it's added to the
outgoing config.

## Post-call term list (`termenlijst.yaml`)

After the call, the report model can say where a term from the client's list
was meant while speech recognition wrote an ordinary word or a name that looks
or sounds alike (`ROI` written as the first name `Roy`, `Teamleader` written as
`Team Leader`). This is its own task, `report_terms` (`REPORT_TERMS_LLM_*`),
that rides along in the one report call as long as it resolves to the same
provider and model as `report`; see `src/oncue/modules/reports/term_corrections.py`.

The term list for that step merges three sources, in this order, without
duplicates:

1. `termen` from the client's `klant.yaml` (the live list above);
2. `termenlijst.yaml` in the same client folder, optional and post-call only;
3. the global `config/transcript_normalization.yaml` (its `terms`, and its
   `variants` as `bron -> doel`).

A call without a client uses the global list only.

`termenlijst.yaml` takes the same entry syntax as `termen`, as a list under
`termen`:

```yaml
# data/clients/<slug>/termenlijst.yaml -- synthetic example, not a real client
termen:
  - Wattelaar
  - Teamleader
  - ROI
  - Turbinewacht
  - VWA -> VBA
```

It is never sent to the live transcriber, so the live cap of 200 does not apply.
Its own limits: at most 5000 entries, each a non-empty string of at most 64
characters without a line break or `;`, a file of at most 1 MiB, and the only
key is `termen`. The file is read through the same client-folder path safety as
`klant.yaml` (`KLANTEN_ROOT`), and a `termenlijst.yaml` that resolves outside
that root (a symlink) is refused. A file that fails validation is left out of
that call's report with an ERROR in the log naming the entry by its number,
never by its text; the other two sources still count.

Per segment, only the terms that resemble something in it go to the model, in
the user part of the prompt, so they pass `apply_outbound_pii` like the
transcript does (`PII_REDACTION`, `TRUST_OWN_TENANT`). The code then checks
every correction: the target is in the list and was a candidate the model saw,
the source really occurs at that place in the original segment, the PII policy
did not change how often it occurs there, and no word is lost. The report keeps
the original transcript (`full_transcript`) and lists the accepted corrections
in `term_corrections`, each with `segment_index`, `source`, `occurrence`,
`target` and `reason`. `term_corrections_pii_limited` counts the segments with
candidate terms that were anonymised before the model saw them: a name stripped
to `[NAAM]` there is not corrected. With `REPORT_REDACT_PII=true`, `source`,
`target` and `reason` are redacted on disk like the rest of the report. The
dashboard's `report_enriched` event carries only the counts.

## Auto-stop on silence

A recording stops by itself when both tracks (the other side's system audio and your microphone)
have been quiet for `RECORDER_AUTOSTOP_SILENCE_SECONDS`, so a forgotten STOP does not leave the
recorder running for hours. The notetaker (recorder page and bar) defaults to 120 seconds; the
copilot recorder (`scripts/record_call.py`) defaults to off. `0` switches it off, and the value
should be at least 90. Both recorders read the `RECORDER_AUTOSTOP_*` settings from `.env`; no shell export is needed.

- The clock starts at the first audible chunk, so silence before the call begins never stops a recording.
- A pause suspends the clock, and audio during a pause does not count as speech.
- One track talking is enough to keep the recording alive.
- "Quiet" is a level in dBFS, the unit of the recorder's level meter: `RECORDER_AUTOSTOP_PROSPECT_DB`
  (default -50) for the system audio and `RECORDER_AUTOSTOP_SELF_DB` (default -40) for the
  microphone, where room noise sits higher. The defaults come from 22 real recordings: speech on
  the system track sits above -42 dBFS (5th percentile) and on the microphone above -49, while the
  microphone's room noise after the hang-up stays under -38 (99th percentile) and the system track
  after the call is digital silence. The longest quiet stretch inside a call was about 2 minutes
  on the microphone, but never on both tracks at once for as long as the window.

### Silence is not transcribed

After a recording, a track whose peak level stays below `TRANSCRIBE_SILENT_TRACK_PEAK_DBFS`
(default -60 dBFS) is not sent to the transcription backend, because a speech model can invent a
sentence on silence. This covers a solo recording, or a call where the other side never made a
sound. When every track is silent there is no transcript. An invalid or positive value falls back
to -60 with a warning. Live transcription is not affected.

A track with speech can still have long quiet stretches. On the other side's track (`prospect` or
`system`), a transcribed segment is dropped when no 100 ms chunk between its start and end reaches
`RECORDER_AUTOSTOP_PROSPECT_DB`. The microphone track and tracks with any other name keep every
segment, because soft speech of your own can stay below the microphone's quiet level. A segment
that cannot be measured is kept, and so is every segment when the level is invalid or positive
(with a warning). The log names the number of dropped segments per filtered track.

### "Is the call over?" when only the other side goes quiet

When the other side's track has been quiet for `RECORDER_PROSPECT_QUIET_ASK_SECONDS` (default 180)
while the microphone still carries sound, as in a room conversation after the meeting ended, every
recording (with or without Live coach) asks "Is the call over?". It uses the same answer window and
stop-on-no-answer as the keep-recording question. `0` switches it off.

- It arms only after the other side was heard once, and not while paused. It asks whatever the capture state: a finished call with the window left open shows up as a lost capture, and that is the case it exists for.
- Any sound from the other side restarts the clock and closes a pending question.
- After "keep" it asks again only after another full quiet window.
- When both tracks are quiet the auto-stop and the Live coach question own it.
- A stop by silence is visible: the recorder page and the bar show "stopped after N s of silence",
  `metadata.json` gets an `auto_stop` entry, and the transcript ends with a line at the stop point.

## Notetaker audio and retention

The notetaker (the **Record** button of the library and the bar) writes `prospect.wav` and `self.wav` into
`data/sessions/<timestamp>/`. Both WAV files and the session folder are owner-only
(0600 and 0700), also when start-up recovery rebuilds a WAV header.

- `NOTETAKER_KEEP_AUDIO=true` (default) keeps both WAV files after transcription.
- `NOTETAKER_KEEP_AUDIO=false` deletes them only after `transcript.md` has been written
  successfully. A failed or still-pending transcription keeps the audio; `metadata.json`
  then records `audio_removed` and `audio_removed_at`, and the library shows "audio removed
  after transcription". This setting is independent of `RECORD_AUDIO`, which governs the
  live copilot route.
- `NOTETAKER_AUTOSTART=false` (default) keeps the automatic-start question off. On macOS
  14.2+, `true` makes the idle notetaker ask when a listed call app uses the microphone for
  about two seconds. Nothing records without Yes; off until the acceptance run on a real Mac
  (ADR-005 point 9). Other platforms ignore it with one log line.
- `AUTOSTART_NAME_FROM_BROWSER_TITLE=false` (default) keeps the browser prompt named after the
  browser. `true` names it after the meeting service in the front tab's title (Automation
  permission); it only names the prompt and never decides whether one is asked.
- `CALENDAR_CONTEXT_ENABLED=false` (default; a broken value stays off) lets the Mac shell post the next call
  items to `POST /api/context/calendar` when `true`; held in memory only, cleared when turned off. A new
  recording is named after the matching call item (read once, at the start); a later rename wins.
- `CALENDAR_ICS_URL=` (Windows only; empty by default) is the private ICS link of your calendar (Outlook "publish calendar", Google "secret address in iCal format"). Treat it as a password: whoever has it reads the whole calendar. It is set in the Recording tab (the field never shows it again; Save stores it, Remove clears it) and stored in `.env` inside your own profile (the app-support folder of the packaged app), never logged, and is fetched (https only, every 5 minutes) only while "Use calendar for names" is on. A new recording is then named after the matching call (a call link of Teams, Google Meet, Zoom or Proton Meet in the location, description or URL; start within 10 minutes of the recording). Only title, start, end and call service are kept in memory; removing or replacing the link drops them at once.
- `DATA_RETENTION_DAYS` (default `0`, off) also removes whole notetaker session folders
  older than the window. A folder that is still recording (`.recording`) or pending
  transcription (`.transcribe-pending`) is never removed. `scripts/retention_purge.py`
  and `scripts/purge_session.py` apply the same rule.
- Trashed notetaker recordings are permanently deleted at the earlier of 30 days
  after trashing and their start time plus the effective retention days. A linked
  client's `klant.yaml` `bewaren_dagen` overrides `DATA_RETENTION_DAYS`, including
  `0` (no recording deadline). Without a readable start time, only the 30-day
  limit applies. A missing or unreadable deletion marker keeps the item in trash.
  Restoring before expiry preserves the recording; dry runs delete nothing.
  Enabled cron retention and `purge_session.py --before-date` run the same trash
  sweep as the app; only that sweep deletes trashed items. A failed bulk session is
  logged with its ID, counted as `failed_sessions` and keeps its folder for a retry;
  both CLIs continue with other sessions and exit non-zero if any session failed.

## Tap warnings in the notetaker

The notetaker watches the system track (the other side). Exact zeros after the track carried signal
mean the tap is lost: the recorder page and the bar warn at once, it reattaches up to 3 times per
dropout (a later, independent dropout gets 3 attempts of its own), and the transcript gets a line
at the lost and the reattached moment. The thresholds are `AUDIO_TAP_SIGNAL_LOST_WARN_SECONDS`
(default 30) and `AUDIO_TAP_HEARTBEAT_SECONDS`.

A system track that is exact zero from the very start while the microphone carries signal for
`AUDIO_TAP_NO_SYSTEM_AUDIO_WARN_SECONDS` (default 120) gets a calm `no_system_audio` note: the call may not
play through this computer. It is warning only, never a reattach, is logged once in `recorder.log`
and recorded in `tap_events` of `metadata.json`, and clears at the first real system signal.

## Model pick, report wording and word lists

An empty model pick in the dashboard ("Select a model") sends no override: the default AI service
(`LLM_PROVIDER`, `LLM_MODEL`) stays in force, and so does the code default when no service is the default.

## AI services

AI services live in `ai_services.json` next to `.env` and are managed in the AI tab of the settings
window: several services, each with its own key, plus an optional custom OpenAI-compatible service. One
service is the default, or none. `LLM_PROVIDER`, `LLM_MODEL` and the provider keys in `.env` are written
from that register (the default service); editing them by hand is put back at the next start.
Per-task variables (`<TASK>_LLM_PROVIDER`) still work and win over the default, but not over a
recording's explicit choice: the service (or "None") chosen when a recording starts handles its summaries
and its report. The live help during the conversation follows the default and the per-task variables.

The report prompt speaks of a seller and a prospect only for a call on the `sales` domain preset
without call-preset labels. The `notetaker` preset and any call without a sales preset get a
neutral prompt that names the two speakers by the preset's `ui_labels` (neutral by language when
it names none) and tells the model to write the summary in the call language (`CALL_LANGUAGE`
when chosen, else `DEFAULT_CALL_LANGUAGE`).

`config/transcription_vocabulary.yaml` and `config/transcript_normalization.yaml` are found the
way the rest of the app finds its files, whatever the working directory: a copy in the app
support folder first, then the bundled one (checkout, pip/pipx install, packaged app). An
absolute `WHISPER_VOCABULARY_CONFIG` is used as given.

### A vocabulary file per customer

Copy `config/transcription_vocabulary.yaml`, replace the `terms` with the customer's product
names, systems and jargon, and point `WHISPER_VOCABULARY_CONFIG` at the copy. Only list terms
Whisper gets wrong: proper nouns, acronyms, compound jargon.

The budget is hard. Whisper reserves 223 tokens for the prompt (the framing `prompt_prefix`
plus all terms), and a Dutch proper noun costs about 4 tokens, so the ceiling is roughly 55
terms. whisper.cpp keeps the last tokens and drops the head, framing sentence included, without
a log line. Check a file before use:

```bash
python scripts/render_vocabulary.py path/to/customer.yaml
```

It prints the exact prompt, the token count (the multilingual tokenizer Whisper uses, offline)
and the margin. Over budget it exits 1 and names the trailing terms past the budget. At startup
the whisper.cpp and mlx backends log a WARNING with the same numbers when the configured file
is over budget.

To find terms from a corrected call, run
`python scripts/vocabulary_candidates.py <raw transcript> <corrected transcript>`: it lists the
words and phrases the correction changed (case-insensitive, word level), ranked by count.

## One model per task

Every LLM task has its own provider, model, timeout and output limit. A task
without its own value falls back to the default AI service (`LLM_PROVIDER`, `LLM_MODEL`, written from the
register, see "AI services") and `LLM_TIMEOUT_MS`; `report_terms` falls back to `report` first. `LLM_PROVIDER` defaults to `none` in the code as well as in `.env.example`: without a `.env` no model is configured, no client is built and nothing is sent. A provider of `none` counts as local for a `klant.yaml` privacy ceiling. A client's
`klant.yaml` privacy ceiling applies to every LLM task, and a task whose provider
is above it is refused. The ceiling covers the transcription backend too:
`WHISPER_BACKEND=groq`, whisper.cpp on a non-loopback `WHISPER_CPP_SERVER_HOST` and an
unknown backend count as `public`, so a `local` or `tenant` ceiling refuses them at start-call.
A provider other than the global one needs its own
`<TASK>_LLM_MODEL`. Timeout and output-limit defaults live in `src/oncue/core/llm_routing.py`;
the default model is in `DetectorConfig` (`core/config.py`) and the models offered in setup are in
`config/llm_models.yaml`. Not every task runs in every call: `phase` needs `AUTO_PHASE_DETECTION`,
`insight` needs `INSIGHT_ENABLED` plus the deep-insights entitlement, `report` and `report_terms`
run after the call. [MODELS.md](MODELS.md) has the full rule. ADR-009 proposes a profile-to-task
matrix but its status is Proposed: it is not built.

| Task | Does | Keys |
|---|---|---|
| `detector_confirm` | confirms a pain point | `DETECTOR_CONFIRM_LLM_PROVIDER/_MODEL/_TIMEOUT_MS/_MAX_OUTPUT_TOKENS` |
| `window_classifier` | classifies a transcript window | `WINDOW_CLASSIFIER_LLM_PROVIDER/_MODEL/_TIMEOUT_MS/_MAX_OUTPUT_TOKENS` |
| `phase` | detects the call phase | `PHASE_LLM_PROVIDER/_MODEL/_TIMEOUT_MS/_MAX_OUTPUT_TOKENS` |
| `suggestions` | follow-up questions | `SUGGESTIONS_LLM_PROVIDER/_MODEL/_TIMEOUT_MS/_MAX_OUTPUT_TOKENS` |
| `summary` | running conversation summary | `SUMMARY_LLM_PROVIDER/_MODEL/_TIMEOUT_MS/_MAX_OUTPUT_TOKENS` |
| `script_tracking` | script coverage | `SCRIPT_TRACKING_LLM_PROVIDER/_MODEL/_TIMEOUT_MS/_MAX_OUTPUT_TOKENS` |
| `slides` | generated slides | `SLIDES_LLM_PROVIDER/_MODEL/_TIMEOUT_MS/_MAX_OUTPUT_TOKENS` |
| `insight` | deep insights | `INSIGHT_PROVIDER`, `INSIGHT_MODEL`, `INSIGHT_LLM_TIMEOUT_MS`, `INSIGHT_LLM_MAX_OUTPUT_TOKENS` |
| `report` | post-call summary, overview, keywords, action items | `REPORT_LLM_PROVIDER/_MODEL/_TIMEOUT_MS`, `REPORT_MAX_OUTPUT_TOKENS` |
| `report_terms` | post-call term correction | `REPORT_TERMS_LLM_PROVIDER/_MODEL/_TIMEOUT_MS`, `REPORT_TERMS_MAX_OUTPUT_TOKENS` |

When `report` and `report_terms` resolve to the same provider and model, the
report stays one call. When they differ, the report step makes two calls, and
the term correction only runs when the call has candidate terms. A failing or
refused part never costs the other. The measured recommendation (Sonnet 5 for
`report_terms`, a faster model for `report`) is in `.env.example`.

### OpenRouter fallback models

For tasks on `openrouter`, `<TASK>_LLM_FALLBACK_MODELS` (`INSIGHT_LLM_FALLBACK_MODELS` for
`insight`) or the global `LLM_FALLBACK_MODELS` lists models to try, comma-separated and empty
by default. The task's list wins; `report_terms` reads `REPORT_TERMS_LLM_FALLBACK_MODELS` first, then
`REPORT_LLM_FALLBACK_MODELS`, then the global list.
With a list set, the SDK does not retry a failing model and the task's resolved timeout (`LLM_TIMEOUT_MS` for live tasks, 30 s for `summary`, 300 s for `report`) is split equally over the attempts (the overall cap is unchanged); without a list nothing changes.
A 5xx, 429, timeout or connection error sends the same request to the next model; any other
4xx does not fall back. A stream falls back only before its first chunk. When every model fails,
the last error surfaces. Each attempt passes the privacy ceiling, each switch is logged as a
warning, and other providers ignore the list. OpenRouter's `models` / `allow_fallbacks` fields are not sent.

## Transcription, detection, language and ports

Defaults as in `src/oncue/core/config.py`; `.env.example` carries the commented copies.
What each choice means and where it is measured: [MODELS.md](MODELS.md).

| Key | Default | Meaning |
|---|---|---|
| `WHISPER_BACKEND` | `whisper.cpp` | `whisper.cpp`, `mlx-whisper` (experimental), `parakeet`, `groq` (cloud) |
| `WHISPER_MODEL` | `large-v3-turbo` | One alias: `tiny`, `base`, `medium`, `large-v3-turbo`, `large-v3-turbo-q8_0`, `large-v3`. An unknown alias fails at start. mlx also takes an `owner/name` repo id |
| `WHISPER_MODEL_SOURCE` | `installer` in `.env.example` | Who wrote `WHISPER_MODEL`: `installer`, `speed_check` or `user`. The setup speed check only replaces a value it or the installer wrote; a hand-set model is kept |
| `WHISPER_CPP_MODEL_PATH` | the ggml file of the alias | Explicit model file; the way to use a model with no alias (`large-v3-turbo-q5_0`, `medium-q8_0`, `small-q8_0`) or your own file. Unless explicitly set, packaged apps use their platform model in user data and do not consult `WHISPER_MODEL` |
| `WHISPER_CPP_SERVER_ENABLED` | `true` | Resident `whisper-server`; `false` runs `whisper-cli` per chunk |
| `WHISPER_CPP_THREADS` | `4` | CPU threads |
| `TRANSCRIPTION_ENGINE` | `direct` | `direct` or `whisper.cpp` (forces that backend live) |
| `WHISPER_EAGER_WARMUP` | `false` | Load the model at start instead of on first audio |
| `WHISPER_MIN_SEGMENT_SECONDS`, `WHISPER_MAX_BUFFER_SECONDS`, `WHISPER_MAX_BUFFER_HARD_SECONDS` | 1.2, 4.0, 7.0 | VAD-based segment length |
| `ONCUE_MODEL_URL`, `ONCUE_MODEL_SHA256` | Hugging Face ggml URL, pinned hash | First-start download of the packaged app; a custom URL needs its own hash |
| `EMBEDDING_MODEL` | `paraphrase-multilingual-MiniLM-L12-v2` | One embedding model for every detection router |
| `CONFIDENCE_THRESHOLD_HIGH`, `CONFIDENCE_THRESHOLD_LOW` | 0.85, 0.50 | At or above HIGH: emit; below LOW: drop; between: LLM confirm |
| `LLM_PROVIDER`, `LLM_MODEL`, `LLM_TIMEOUT_MS` | `none`, code fallback `anthropic/claude-haiku-4.5`, 7000 | Default AI service (written from `ai_services.json`) and timeout; see "AI services" and "One model per task" |
| `LANGUAGE` | `en` | UI language (`en`, `nl`) |
| `CALL_LANGUAGE` | unset | Spoken language you chose for your calls (`en`, `nl`, `de`), for live transcription and detection routes. Counts only with `CALL_LANGUAGE_SOURCE=user`, which Settings writes; an unmarked or app-written value is no choice. The app language never sets it. After a call, the notetaker uses this choice (or `WHISPER_LANGUAGE`) for every track. Without one it detects one language per recording (whisper.cpp only): up to five 30 s samples with sound from your microphone track, or from the other track when the microphone is silent, by majority. A tie, a failure, a language other than `en`, `nl` or `de`, or another transcription backend (mlx, Groq) gives `DEFAULT_CALL_LANGUAGE` (default `nl`) |
| `DEFAULT_CALL_LANGUAGE` | `nl` | Live call language, and the language of the report and summary, while you made no choice (`en`, `nl`, `de`; any other value means `nl`) |
| `WHISPER_LANGUAGE` | follows `CALL_LANGUAGE` | Override for the transcriber only |
| `WS_HUB_PORT` | `8760` | The one server: library, notetaker, Live coach, API and WebSocket |
| `WS_HUB_HOST` | `127.0.0.1` | Address the one server binds to |
| `BAR_HOTKEY` | the bar's default, `ctrl+option+r` | Recording-bar hotkey, read by the server when it supervises the bar (source and tarball installs) |
| `ONCUE_NO_BROWSER` | unset | Truthy: `python -m oncue` does not open the library in the browser (the Mac app shell and the launcher set it) |
| `NOTETAKER_IMPORT_MAX_BYTES` | `2147483648` | Largest audio file the library imports (wav, mp3, m4a) |
| `NOTETAKER_TRANSCRIPT_IMPORT_MAX_BYTES` | `20971520` | Largest transcript file the library imports |
| `IMPORT_CONVERT_TIMEOUT_S` | `900` | Seconds one mp3 or m4a import may take to convert (macOS `afconvert`) |

There is one server and one port. `RECORDER_PORT` (8780) and `ONCUE_SWITCH_TIMEOUT_S` are no longer read.
Login startup is not an `.env` setting: in the Mac app it is **Settings > Appearance > Open OnCue at login**. `DIARIZATION_BACKEND`, `WHISPER_CPP_CHUNK_MS`, `MIN_SPEAKERS`,
`MAX_SPEAKERS` and `OLLAMA_MODEL` were removed: nothing reads them. `DIARIZATION_MIN_SPEAKERS` and
`DIARIZATION_MAX_SPEAKERS` are the live diarization bounds and do apply.

## Related References

- [MODELS.md](MODELS.md) for the model behind each setting
- `.env.example` for global defaults
- `docs/TTD.md` section 7 for WebSocket schemas
- `dashboard/js/setup.js` for config payload construction
