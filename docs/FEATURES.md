# OnCue features

OnCue is a local notetaker for conversations, with live coaching as an extra. It runs on macOS (Windows is experimental) and keeps the audio layer local by default. It records and transcribes a conversation on your computer and opens on a library of recordings. Live coaching, which needs no key, detects pain points and objections, tracks talk-time ratios and shows them on a private dashboard. Pro adds a set of licensed capabilities (see the tier matrix below).

English is the default screen language (Dutch: `LANGUAGE=nl`); live calls are Dutch until you choose a call language. Users are sales professionals, recruiters, coaches, interviewers and anyone who wants notes and call support without sending conversations to a third-party SaaS.

---

## Tier matrix

Feature entitlement is enforced in code by `FeaturePolicy` (`src/oncue/auth/feature_policy.py`). This is the one tier table; other documents link here. It lists the feature IDs checked with `allows()` in `src/oncue/auth/license_format.py`.

| Capability | Free (AGPL-3.0, self-host) | Pro (commercial license) |
|---|---|---|
| Live transcription (whisper.cpp, on-device by default; opt-in Groq sends audio off the machine and a non-loopback whisper.cpp server host is not local; the per-client privacy ceiling covers both, see `docs/PRIVACY.md`) | Yes | Yes |
| Talk-time balance visualization + monologue alerts | Yes | Yes |
| Notetaker: Record and transcribe with `transcript.md`, library of recordings, recording bar, pause and markers, auto-stop after 120 s of silence, echo filter (`TRANSCRIPT_ECHO_FILTER`) | Yes | Yes |
| Per-person speakers after the call (`scripts/post_process_call.py`: sherpa-onnx without a token for two speakers or fewer, pyannote with a token for groups), per-customer vocabulary, the "Show me what it does" demo, a readable `_transcript.md` next to each report | Yes | Yes |
| Pain-point, objection, and buying-signal detection (local embedding router, no LLM needed; phase gating dampens early small talk and scheduling talk) | Yes | Yes |
| Coaching dashboard shell (transcript, detections, talk-time) | Yes | Yes |
| Rolling summary + post-call report | Yes | Yes |
| Follow-up question suggestions (need an LLM provider; without a key they produce no events) | Yes | Yes |
| Sample case-slide content (`scripts/seed_cases.py`); slides reach the deck only through Pro presentation automation | Yes | Yes |
| Multi-language routes (NL, EN, DE; Dutch is the default) | Yes | Yes |
| Domain presets `sales`, `sales_en` and a `notetaker` module preset, which follow the call language | Yes | Yes |
| Domain presets `coach`, `recruitment`, `acquisitie` (not in the public build) | No | Yes |
| Local SQLite session + case database | Yes | Yes |
| Local NDJSON audit log (Free) / HMAC-signed audit (recruitment) | Yes | Yes |
| Per-session consent tracking (`CONSENT_TRACKING_ENABLED`) | Yes | Yes |
| Configurable retention + auto-purge (`DATA_RETENTION_DAYS`), run at every start | Yes | Yes |
| GDPR Art. 17 purge-session CLI | Yes | Yes |
| Client folders (`klant.yaml`): linked prospect info, per-client retention, privacy ceiling, cloud-sync-folder warning | Yes | Yes |
| Report delivery to a local directory (`REPORT_DELIVERY_DIR`) | Yes | Yes |
| Presentation automation (`presentation.dynamic_slides`) | No | Yes |
| Telephony audio capture, iPhone-relay / FaceTime (`audio.calltap`) | No | Yes |
| Central tamper-evident audit with hashes only (`compliance.central_audit`) | No | Yes |
| Autostart question and notes layer (microphone-use detection) | Yes | Yes |
| Assistant layer through the autostart prompt (`system.autostart`, needs an installed Live coach) | No | Yes |
| Live coaching guidance (`coaching.live`) | Yes | Yes |
| Sales-script coverage computed locally (`coaching.script_tracking.compute`) | Yes | Yes |
| Sales-script / methodology tracking, live push (`coaching.script_tracking`) | No | Yes |
| Deep insights from a full-transcript LLM lane (`coaching.deep_insights`) | No | Yes |
| MCP bridge, live tools and past recordings (`system.mcp_bridge`) | No | Yes |
| Curated objection-response playbook (`coaching.response_playbook`) | No | Yes |
| Report delivery to a webhook/CRM endpoint (`reports.delivery.endpoint`) | No | Yes |
| HubSpot / CRM sync | Roadmap | Roadmap |
| Team dashboard + shared case library | Roadmap | Roadmap |

> **Note:** Consent tracking, retention/auto-purge, and the purge-session CLI are currently env-configurable and work in both tiers.

**Verified Pro feature IDs in code:**

- `audio.calltap` — telephony process-tap (`src/oncue/audio/telephony_guard.py`, `src/oncue/audio/capture.py`).
- `compliance.central_audit` — central hash-only audit endpoint (`src/oncue/core/compliance_audit.py`).
- `presentation.dynamic_slides` — presentation automation (Pro-gated).
- `system.autostart` — the assistant layer ("notes with the assistant") offered by the autostart prompt and started from it, and only when the Live coach (the detector extra) is installed; without it the prompt offers notes only. It is checked when the prompt is offered and again when the recording starts (`src/oncue/server/layer_policy.py`). It no longer gates the prompt or the notes layer, which are free. Starting the assistant by hand stays free (`coaching.live`). The login-autostart step of the wizard (`src/oncue/wizard/cli.py`) is not gated by it.
- `coaching.live` — live coaching-guidance channel; Free, Pro and Enterprise all include it (`src/oncue/websocket/hub_core.py`, `src/oncue/auth/feature_policy.py`).
- `coaching.script_tracking` — sales-script / methodology tracking; gated WebSocket channel (`src/oncue/websocket/hub_core.py`).
- `coaching.response_playbook` — curated objection-response playbook; the Free tier falls back to a locked teaser (`src/oncue/auth/feature_policy.py`).
- `reports.delivery.endpoint` — HTTP delivery of the finished post-call report to a customer-configured webhook/CRM endpoint (`src/oncue/modules/reports/delivery.py`). Delivery to a local directory (`REPORT_DELIVERY_DIR`) is a separate sink and stays Free in both tiers; on Free, a configured endpoint is skipped with one `WARNING` per process and the directory sink still runs.

A future curated content pack and shared team case library are on the roadmap but are not license-gated today.

---

## What the Free tier includes

The Free tier is the full open-source copilot engine. You get:

- Local audio capture for mic + system audio (AudioTee whole-system tap by default; BlackHole is a manual fallback).
- whisper.cpp large-v3-turbo transcription on your Mac.
- Silero VAD talk-time tracking with a breathing bar in the dashboard.
- Detection of 12 pain-point categories and 5 objection categories per language (English by default, Dutch and German files exist), and buying signals.
- A private coaching dashboard with live transcript, detections, and follow-up suggestions.
- Post-call JSON and Markdown reports, with summary, keywords, action items and an "Open questions" block (shown only when the call left questions open).
- A "Download PDF" button on the report page: the browser's own print-to-PDF with a print stylesheet that leaves out the controls. Nothing leaves the machine.
- Sample case slides via `scripts/seed_cases.py`.
- The sales preset (the coach, recruitment and acquisition presets are not in the public build).
- Client folders (`klant.yaml`): couple a client's company, industry, contact people
  and glossary terms to a folder, with an optional per-client privacy ceiling
  (`local`/`tenant`/`public`) enforced against the configured LLM provider before a
  call starts, an optional per-client retention window, a warning when the client
  folder root lives under a cloud-synced location (iCloud Drive, Dropbox, or a
  File-Provider cloud-storage mount), and an automatic `gesprekken/` call archive.
- No LLM by default (`LLM_PROVIDER=none`); the live cues run local without one. Optional providers per privacy tier: local Ollama, your own tenant (Vertex AI, Azure OpenAI) or public via OpenRouter (one key gives access to many models).

- Several AI services, each with its own key, managed in the settings window; a custom OpenAI-compatible service; one default or "None". A recording can choose its own service (or "None") when it starts, in the library and in the bar; that choice handles its summary and report, while the live help follows the default.

The Free tier is AGPL-3.0. Self-hosting is required; there is no managed cloud service.

### Library (start screen of the notetaker)

OnCue opens on a library of recordings at `http://127.0.0.1:8760/` (or the port in `WS_HUB_PORT`): the library is the home screen of the one server, in the Mac app window and in the browser. Port 8780 of earlier versions is gone. The recorder page is at `/record`; **Live coach** switches the coach on and opens the coach screen at `/dashboard` on the same port. The Mac app is the main route on macOS; the browser is the route on Windows and when you start from source.

- Every session in `data/sessions/`, newest first, with title (from `metadata.json`, else date and time), date, duration (as "22 min" or "1 h 5 min") and status. A running recording shows on top as "Recording" with its elapsed time. Clicking it, or focusing it and pressing Enter or Space, opens its live view at `/record` in the same browser tab or Mac app window. Opening the view leaves recording and Live coach state unchanged; Live coach remains a separate user toggle. Refreshes update the elapsed time without moving keyboard focus. After Stop, the next refresh removes the live row and shows the same session in the list as it is transcribed.
- Both notetaker pages carry the Live coach look and the same app menu: Recordings, Live coach, Settings (the update check) and the Pro features. A Pro feature the license does not entitle shows a lock; clicking it explains the feature and links to the Pro page. With Pro it names where the feature lives instead.
- After a call every track is transcribed in one language: your choice, else one detected per recording from the microphone track (whisper.cpp only), else the default call language (see `CALL_LANGUAGE` in `docs/CONFIG.md`).
- Status is derived, never assumed: `recording` (`.recording`), `transcribing` (`.transcribe-pending`), `failed` (`transcription-failed.txt` or `recovery-failed.txt`), `ready` (`transcript.md`, or a linked report), `incomplete` (audio only). A directory with no transcript, report or audio is skipped.
- A recording opens with the tabs Transcript and Summary. The summary comes from the report in `data/reports/` that is named `<timestamp>_<session id>_report.json` and carries the same `session_id`; without a match the tab is disabled and only the transcript shows. Sessions from the copilot route (UUID directories) are listed when they have a transcript or a report.
- A session whose WAVs were removed after transcription (`NOTETAKER_KEEP_AUDIO=false`) shows "audio removed after transcription" in the list and on the detail page; the API reports this as `audio_removed`.
- Login startup is an explicit setting and is off by default. In the Mac app it is **Settings > Appearance > Open OnCue at login**; a start at login opens no window. It is separate from the autostart question for calls.
- On first start the library shows the speech-model download progress and keeps Record disabled until it is ready.
- Library API, local only like `/status`: `GET /api/sessions`, `GET /api/sessions/<id>` and (for the menu's Pro locks) `GET /api/entitlements`, which returns the active tier and its feature ids without key material.
- The library has a search box and a table of recordings. Idle library sessions, including legacy Live coach/UUID sessions, can be trashed from the row menu and restored or deleted for good from the **Trash** view (`GET /api/trash`, `POST /api/sessions/<id>/trash`, `POST /api/trash/<id>/restore`, `DELETE /api/trash/<id>`; the trash view states the 30-day emptying). Deletion and expiry use the shared eraser (also bundled in installed apps) for folders and linked reports, databases, uploads, client archives and audit stores; failures are logged and keep the entry for retry. Expiry is the earlier of 30 days after deletion and start plus client `bewaren_dagen` (otherwise `DATA_RETENTION_DAYS`; zero has no deadline).

#### Recording downloads

`GET /api/sessions/<id>/transcript.txt` downloads the complete stored transcript as UTF-8
plain text, preserving its readable speaker labels and timestamps. `GET /api/sessions/<id>/summary.md`
downloads the stored short summary, overview, keywords, action items and open questions as Markdown
(`?form=<id>` selects a stored summary form). `GET /api/sessions/<id>/transcript.md` gives the transcript as
Markdown (a heading with the recording title, the date, one paragraph per transcript line), and
`GET /api/sessions/<id>/transcript.docx` and `GET /api/sessions/<id>/summary.docx` (also with `?form=<id>`)
give the same content as a Word document, written without extra dependencies and with the same bytes for the same input.
All five use the library's loopback-client and origin guard, return `Cache-Control: no-store`, and send
an attachment filename built from the recording date and an ASCII-safe title (session id fallback).
Unknown, invalid, symlinked or trashed recordings and missing requested content return 404;
recording or transcription in progress returns 409. Unreadable transcripts or invalid summary fields return 500.
`GET /api/sessions/<id>/audio` downloads the recording's tracks mixed into one mono file: an .m4a (AAC) on macOS, a .wav elsewhere or when the conversion fails. It returns 404 `audio_removed` once the audio was removed after transcription and 409 while the recording is in progress.
The detail view has three groups: **Transcript** (.txt, .md, .docx, Copy), **Summary** (.md, .docx, Copy) and **Audio** (a single link, disabled once the audio was removed). The summary links follow the form shown on the Summary tab. Copy puts the exact text of `transcript.txt` or of the shown `summary.md` on the clipboard and says "Could not copy." when that fails; it is disabled when the matching downloads are. The links use these endpoints. In the Mac app they open a save panel; in the browser they download as usual. A recording's detail view lists the section headings of the summary on screen as a table of contents when there are at least two.

#### Summary forms

A finished recording can be summarised in more than one form, independent of the call preset: **Short report**, **Full report** and **Action items only** (`config/summary_forms.yaml`; the wording the model gets lives there, not in code). The Summary tab shows a chooser; choosing a form that has not been generated starts it as a background job. Only one job runs at a time across the server: a second request for another recording or form is refused with `429` until the first ends, and a repeated request for the running one returns that job. A summary is stored per recording and form under `summaries/`. It needs a recording with a transcript and an LLM provider for the report task (`REPORT_LLM_PROVIDER` or the global `LLM_PROVIDER`); with the provider `none` the generation fails with a visible reason and nothing is written, and the transcript stays available. Endpoints: `GET /api/summary-forms`, `GET /api/sessions/<id>/summaries`, `GET` and `POST /api/sessions/<id>/summaries/<form>`.

#### Import

The **Import** button in the library adds a recording that was made elsewhere. Accepted files are judged by their content, not their name:

- **Audio** (`POST /api/library/import`): a WAV in the format the recorder writes (16 kHz, 16-bit, mono), or an mp3 or m4a, which OnCue converts to that WAV with macOS `afconvert`. Conversion works on a Mac only; on other systems an mp3 or m4a is refused (415). The file is then transcribed like a recording. Limits: `NOTETAKER_IMPORT_MAX_BYTES` (2 GB), `IMPORT_CONVERT_TIMEOUT_S` (900 s).
- **Transcript** (`POST /api/library/import/transcript`): a Fireflies JSON or Markdown export becomes a transcript-only recording, with no audio. A file in another format, with invalid encoding or without text is refused with a reason, never partly imported. Limit: `NOTETAKER_TRANSCRIPT_IMPORT_MAX_BYTES` (20 MB).

Both endpoints use the library's loopback-client and origin guard. Files stay on the machine.

#### Recording folders

The library lists folders with recording counts above the table, alongside **All recordings**
and **Not in a folder**. Selecting a folder filters through the API; the running recording
stays above every view. Create, rename and delete controls live in this list. Delete asks for
confirmation in the page and keeps every recording under **Not in a folder**.
Each recording's action menu offers **Move to folder**, including **Not in a folder**.
Forms support Tab, Enter and Escape, and API name validation appears beside the name field.
These controls work in the browser and the Mac app shell.
Each recording belongs to at most one folder. These folders are independent of client folders.
Every endpoint uses the library's existing loopback-client and browser-origin guard.

| Request | Body / query | Response |
| --- | --- | --- |
| `GET /api/folders` | None | `{"folders": [{"id": "<opaque id>", "name": "Projects", "session_count": 2}]}` |
| `POST /api/folders` | `{"name": "Projects"}` | Created folder with `id`, `name`, `session_count` (201) |
| `PATCH /api/folders/<id>` | `{"name": "Archive"}` | Renamed folder with the same id and current count (200) |
| `DELETE /api/folders/<id>` | None | `{"ok": true}` (200) |
| `PUT /api/sessions/<id>/folder` | `{"folder_id": "<opaque id>"}` or `{"folder_id": null}` | `{"id": "<session id>", "folder_id": "<opaque id>"}` or a null folder (200) |
| `GET /api/sessions` | Optional `folder_id=<id>` or `folder_id=none`; combines with `q` | Existing session rows plus nullable `folder_id` |

Omitting the filter lists all recordings. `folder_id=none` selects recordings not in a folder.
Session detail also includes nullable `folder_id`. Folder counts include only sessions visible
in the library, excluding trash, empty directories and missing recordings. Assignment accepts
visible recordings only. Trashing preserves an assignment and restoring returns the recording
to that folder. Deleting a folder unfiles all its sessions, including those in trash, without
deleting or trashing recordings. Retention is unchanged.

Names are trimmed and normalized to Unicode NFC, contain 1–80 characters, and are unique
case-insensitively using Unicode case folding. Unicode names are accepted; `/`, `\`, control,
format and surrogate characters are rejected. IDs are opaque and do not depend on names.
Malformed names, ids or request bodies return 400, unknown folders or recordings return 404,
duplicate names return 409, and corrupt/unreadable storage or failed writes return 500.
Missing fields never unassign a recording: unassignment requires explicit JSON null.

The local index is `data/sessions/.folders.json` (schema version 1), derived from the configured
sessions directory. It contains folder names keyed by id and session-to-folder assignments.
One in-process lock covers reads and the full read-modify-write operation; writes use an
exclusive temporary file, flush/fsync and atomic replacement. An absent index starts empty;
an unreadable, invalid, unsupported-version or symlinked index is refused without overwriting it.
The one server owns mutations. Assignments for permanently removed recordings remain inert
in the index and do not count as sessions.

### Recording bar (macOS 14.2 and later)

The recording bar is a standard feature of the notetaker route on macOS 14.2 and later. In the one-line install it is `OnCue Bar.app` in the `bin/` folder; in the .dmg app it is `Contents/Helpers/OnCue Bar.app` and starts with the app.

- A small floating block at the top right of the screen, with the menu bar. It shows on every desktop and above a full-screen video-call app, and it never takes focus from the app you are in.
- Record, stop, pause, resume and add a marker, from the block or the menu bar.
- A global hotkey, Control-Option-R, starts and stops a recording. Change it with `BAR_HOTKEY` in `.env`.
- The X at the right edge of the bar, or "Quit OnCue" in the right-click menu, closes the bar and OnCue. A running recording is finished first, so nothing is lost. The question follows the app language.
- After a hard stop (power loss, force quit) at most the audio since the last write to disk is lost, plus the markers and pauses of that stretch.
- A recording stops by itself after 120 seconds of silence on both tracks (see "Auto-stop on silence" in `docs/CONFIG.md`). The bar and the recorder page say "stopped after N s of silence" and the transcript gets a line at that point. `RECORDER_AUTOSTOP_SILENCE_SECONDS=0` turns it off.
- A Mac without the bar works the same: the installer says so once. On Windows the recording page in the browser stays the control.

#### Automatic start for the notetaker (off by default in this release)

Set `NOTETAKER_AUTOSTART=true` in `.env` (macOS 14.2+). While the notetaker is idle, OnCue reads once a second which process is using the microphone (Core Audio, per process; it never reads audio). When a listed app has used it for about two seconds, the bar shows "<App> is using your microphone. Record?" with Record and No, and the OnCue app shows the same question in its consent window. The bar and the consent window let you choose between notes and notes with the assistant when both are offered; with only notes offered they show only that choice. The list covers Teams, Zoom, Webex, Slack, Google Meet, FaceTime, Safari, Chrome, Firefox, Edge, Arc and Brave, including microphone-holding helpers, plus the macOS call daemons for phone calls.

- Yes starts through the normal Record path, so every existing check applies (including a first-start gate that is still downloading the speech model). No records nothing and asks nothing more for that app until it releases the microphone.
- An app or browser that is only open, without using the microphone, asks nothing. The question disappears when the app releases the microphone before you answer.
- A call answered on the iPhone does not reach the Mac as microphone use, so this does not trigger for it; the Live coach route detects phone calls separately. Incoming and outgoing calls on the Mac (phone, FaceTime and the apps above) do trigger it.
- Accepting a phone-call prompt records the caller through the call tap (`audio.calltap`, Pro); without it OnCue logs the Pro-required warning and records the system mix.
- A recording that an accepted prompt started stops when all recognised call apps have released the microphone; see "Runtime auto-arm details".
- Other platforms ignore the setting with one log line. The question and the notes layer are free; "notes with the assistant" through the prompt needs `system.autostart`, and starting the assistant by hand stays free. The setting is off by default until the acceptance run on a real Mac has passed (ADR-005 point 9). See `docs/decisions/ADR-003-call-detection-by-microphone-use.md` and `ADR-005-one-recording-notetaker-first.md`.

The OnCue app can also show the question as a macOS notification, so it is seen when the bar and the library are closed. Turn on "Show the autostart question as a notification" in Settings; it is off by default, and only turning it on asks macOS for permission. The notification offers only Record (notes) and No; the choice to add the sales assistant stays in the bar and the consent window. A button answers the same open question as the bar (same `prompt_id`); a click on the notification itself brings the consent window forward. The notification disappears once the question is answered, expires or is withdrawn; when a button's answer does not reach OnCue or OnCue refuses it, the notification comes back. This notification is a development-build feature: it is not signed or notarised yet, and is not claimed to work outside the development environment until the real-Mac acceptance run has passed. When notifications are not allowed, or macOS holds them back under Do Not Disturb, a Focus or screen sharing, the consent window still shows the question as before.

Optionally, `AUTOSTART_NAME_FROM_BROWSER_TITLE=true` (default `false`) names a browser prompt after the meeting service in the front tab's title (Google Meet, Microsoft Teams, Zoom, Proton Meet), read through Automation. It only names the prompt; it never decides whether one is asked. `CALENDAR_CONTEXT_ENABLED=true` (default `false`, "Use calendar for names" in the Recording tab) lets the Mac shell read the calendars on this Mac (all of them; the call-link filter narrows the items down) and hand the call items near now to the server, every 60 seconds. The Calendars permission is only asked while the switch is on. The server holds them in memory (title, start, end and call-link host; no notes, attendees or location). A new recording that starts within 10 minutes of a matching call item is named after that item; renaming it afterwards still works and wins. Notes never leave the shell, and everything stays on this computer in memory; turning the switch off clears it at once. On Windows a private ICS link can be stored from the Recording tab (Save and Remove); the link stays on this computer and is never logged. While the switch is on and a link is saved, OnCue fetches it (https only, every 5 minutes) and a new recording is named after the matching call, like on the Mac: only call items that start from 10 minutes before to 20 minutes after the fetch count, recurring events and moved occurrences are expanded, and only title, start, end and call-link host are kept (never the description, location, attendees or link). All-day events, events without a call link and events with an unknown time zone are skipped. Removing or replacing the link drops the held names at once. Reading the calendar uses `icalendar` (BSD-2-Clause) and `recurring-ical-events` (LGPL-3.0-or-later, an unmodified separate package whose licence text ships with the installer), both in the `windows` extra. Naming a prompt from a calendar and the permission fallbacks for these optional signals are planned and not available yet.

---

## What Pro adds

Pro unlocks the license-gated capabilities enforced by `FeaturePolicy`. Live coaching (`coaching.live`) is not among them: it is free.

1. **Presentation automation** (`presentation.dynamic_slides`). Pro-gated presentation control during the call.
2. **Telephony capture** (`audio.calltap`). Route iPhone-relay and FaceTime audio via `PROSPECT_SOURCE=audiotee_call` without virtual audio devices.
3. **Central tamper-evident audit** (`compliance.central_audit`). The raw record never leaves the machine. The server receives a pseudonymous SHA-256 hash of each record plus the license key. It is on by default for Pro because `CONSENT_TRACKING_ENABLED=true`.
4. **Assistant layer through the autostart prompt** (`system.autostart`). The autostart question itself and its notes layer are free. With `system.autostart` and an installed Live coach the prompt also offers "notes with the assistant" (`notes_plus_assist`), for video calls and for phone calls alike. The licence is checked when the prompt is offered and again right before the recording starts; when it lapsed in between, nothing starts and the next prompt offers notes only. After the grace window only this layer disappears; the question stays.
5. **Video and browser calls in the prompt.** The prompt appears for Teams, Zoom, Webex, Slack, Google Meet, FaceTime and for calls in Safari, Chrome, Firefox, Edge, Arc and Brave (Teams, Meet, Proton Meet and Zoom in a browser), detected by microphone use. The manual Start Call button stays available in every tier.
6. **Phone calls in the prompt.** The same monitor detects an active macOS phone or FaceTime call through the macOS call daemons and asks the same question. The copilot only *detects* an in-progress call -- macOS places the underlying call itself via Continuity/iPhone-relay; this is not a dialer or CRM click-to-call integration. Capturing the caller through the call tap (`audio.calltap`) stays Pro (item 2).
7. **Sales-script / methodology tracking** (`coaching.script_tracking`). Tracks adherence to a configured sales script or methodology.
8. **Curated objection-response playbook** (`coaching.response_playbook`). Curated responses to detected objections; the Free tier shows a locked teaser instead.
9. **Report delivery to a webhook/CRM endpoint** (`reports.delivery.endpoint`). Sends the finished post-call report to a customer-configured webhook or CRM endpoint; delivery to a local directory stays Free in both tiers.
10. **Deep insights** (`coaching.deep_insights`). A minutes-latency analysis of the full transcript with a frontier or own-tenant LLM, next to the free live cues.
11. **MCP bridge** (`system.mcp_bridge`). Every MCP bridge tool, the live tools and the past-recordings tools, needs it.

Pro is a commercial license. Contact info@vincentvandeth.nl for terms.

### Runtime auto-arm details (video + telephony)

The runtime auto-arm monitor (`src/oncue/core/autostart_monitor.py`) keeps its detect -> consent-arm -> session-arm state machine. On macOS, the hub supplies both channels from one `MicTrigger` microphone observation per cycle, with no process-presence fallback. Other platforms retain the existing process detectors:

- **Video.** Microphone use by a listed meeting app or browser; elsewhere, `resolve_meeting_app_target` in `src/oncue/audio/capture.py`.
- **Telephony.** Microphone use by FaceTime or a listed call daemon; elsewhere, `resolve_telephony_call_target` in `src/oncue/audio/telephony_guard.py`.

Both sources share the same consent-arm gate (`detect_prompt_consent` in the one server, `detect_autostart_consent_arm` in the legacy hub) -- there is one auto-arm capability with two ways to trigger it. It never starts recording silently:

1. **Detect.** On macOS, a listed app must use the microphone for `AUTOSTART_DEBOUNCE_ARM_POLLS` times `AUTOSTART_POLL_INTERVAL_S` seconds. The adapter selects one app and retains it until debounced release. Merely running Chrome, Teams or a call daemon never triggers. Elsewhere, exactly one candidate process per source must be present for the configured poll count.
2. **Consent-arm.** No licence is needed for the question. The consent-arm gate must pass: `CONSENT_TRACKING_ENABLED` must be `true` and `CONSENT_TIER` must not be `off`. The legacy hub also needs the login-autostart agent (`nl.vincentvandeth.oncue`, installed by `scripts/first-run.sh` or the wizard step) with `RunAtLoad` enabled; the earlier login item also keeps that gate open until it is replaced. The one server, and so the Mac app, needs no login agent. Only then does the monitor surface a consent-tick prompt (`autostart_consent_required` on the `system` WebSocket channel). On macOS, `process` names the app, including `FaceTime` for a matched call daemon.
3. **Session-arm.** The session only starts once the user explicitly confirms via `POST /api/autostart/confirm` (and declines via `/decline`); both need the open prompt's `prompt_id` and answer 409 otherwise. A prompt expires after more than 10 s without an observation and on a manual start, and auto-arm pauses while another route runs. Declining or losing the trigger before confirmation resets the prompt without starting anything. On macOS, release debounce is `AUTOSTART_DEBOUNCE_DISARM_POLLS` times the poll interval in seconds; a call that already prompted cannot ask again until release. Elsewhere, disappearance uses the existing poll count. The prompt carries `offered_layers`: `["notes"]` without `system.autostart` or without an installed Live coach, `["notes", "notes_plus_assist"]` with both.
4. **Release.** In the one server, an accepted autostart recording stops through the normal stop path when every recognised call app has released the microphone (debounced). Another call app still holding the microphone keeps it running, and failed reads pause the release count. A recording you started by hand is left alone, and silence stop remains a separate end signal.

Detection runs on every tier. Settings controls `NOTETAKER_AUTOSTART` live (default off): Off stops observation and withdraws an open question; On starts the monitor when `AUTOSTART_MONITOR_ENABLED` permits it. Re-saving On preserves the current call identity. Off and shutdown wait at most two seconds for a poll, then cancel the monitor. Unsupported Macs log once at startup and do not poll. The legacy hub keeps its master-switch behavior. Poll interval and debounce use the shared `AUTOSTART_*` values in `.env.example`.

The trigger also picks the prospect audio source for the session it arms. In the one server, accepting a telephony prompt carries `prospect_source = "audiotee_call"` through the recording controller into `RecorderEngine`, overriding `PROSPECT_SOURCE` for that recording. The recorder uses the phone-call tap for Continuity and FaceTime audio. Video prompts, manual starts and bar starts pass no prospect source and keep the recorder's existing system-mix behavior, regardless of `PROSPECT_SOURCE`. The override is local to the accepted start and cannot carry into the next recording; it is not a consent audit field. Without `audio.calltap`, the recorder logs the existing Pro-required warning and records with the system mix excluding telephony. Missing AudioTee binaries and vanished call processes retain their existing warnings.

In the legacy hub, a telephony trigger stores the same per-call override in the start-call config; the transcriber and talk-time modules read it when they start. A video trigger keeps the configured `PROSPECT_SOURCE`. Without `audio.calltap`, that path falls back to the configured source with a warning. The manual Start Call path is unchanged.

**Real-device verification is an operator step, not covered by CI.** The mocked unit tests (`tests/test_autostart_monitor.py`) inject both `detect_fn` and `telephony_detect_fn`, so CI never shells out to `pgrep` or requires a real call. Confirming the telephony trigger, and that the phone-call audio actually arrives in the transcript, against a real `avconferenced` process requires placing an actual phone or FaceTime call through Continuity/iPhone-relay on a real Mac and watching the consent prompt fire -- there is no way to simulate a genuine Continuity call in CI, so this step must be run manually by whoever ships a change to this path.

---

## Compliance angle for recruitment

Recruitment use of AI-driven decision support is classified as high-risk under EU AI Act Annex III, section 4. This makes an auditable processing log legally relevant, not only a privacy nice-to-have.

OnCue supports this through:

- A recruitment preset with PII redaction before any LLM call (Pro distribution, not in the public build).
- A local append-only audit log with optional HMAC signing.
- Pro-only central hash-chain audit (`compliance.central_audit`) that sends tamper-evident hashes, not transcript content, to a central endpoint.
- Per-session consent tracking (`CONSENT_TRACKING_ENABLED`) and a GDPR Art. 17 purge-session CLI, both env-configurable and available in all tiers today.

These features support compliance work. They do not guarantee compliance by themselves. The deploying organization remains the controller and is responsible for lawful basis, retention policy, DPA coverage, and human oversight. See [DPIA_RECRUITMENT.md](DPIA_RECRUITMENT.md) for the full DPIA template.

---

## Pricing

Pricing is not published in this repository. Public plan bands are on the [landing page](https://oncueassistant.com). For Pro and Enterprise licensing, contact info@vincentvandeth.nl.
