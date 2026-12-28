# Functional specification: OnCue

This document describes what OnCue does from the user's perspective.
It is meant for sales managers, sales professionals, and anyone who wants to assess
whether this product is useful, without needing to know the technical details.

---

## What is OnCue?

OnCue is a local notetaker for conversations, with live coaching as an extra. It
records both sides of a call on your own computer, transcribes it there and writes
the transcript to a file when you stop. The live coach, which needs no key, also shows
talk-time balance, pain points, objections and buying signals while you talk.
English is the default language; Dutch is a setting.

Everything runs on your own computer: macOS (main platform) or Windows (experimental).
Your call recording does not go to an external service unless you configure that yourself.
Which features are free and which are Pro is in the one tier table in
[FEATURES.md](FEATURES.md).

---

## The notetaker: record and transcribe

OnCue opens on the **library**: your recordings, newest first, with title, date,
duration and status, a search box, folders, a trash, and an **Import** button for audio
or a transcript made elsewhere. **Record** starts a recording; the **Live coach**
button switches to the coaching dashboard.

- **Record and stop.** Both tracks are recorded: your microphone and the system audio.
  After **Stop** the audio is transcribed on your computer and `transcript.md` is written,
  with **Open transcript** and **Show in Finder**. No LLM is called for this.
- **Recording bar** (macOS). A floating bar with record, stop, pause, resume and marker
  buttons and a global hotkey (default Control-Option-R). Markers and pauses share one
  recording clock and show in the transcript. The .dmg app starts the bar itself.
- **Auto-stop.** A recording stops after 120 seconds of silence on both tracks; the bar
  says so and the transcript gets a line. `RECORDER_AUTOSTOP_SILENCE_SECONDS=0` turns it off.
- **Echo filter.** Without a headset your microphone hears the other side's loudspeaker.
  Those microphone lines are dropped from the transcript (`TRANSCRIPT_ECHO_FILTER`, on by default).
- **Tap warnings.** If the system-audio tap goes silent or is lost, OnCue warns, tries
  to reattach and puts a line in the transcript about it.
- **One route at a time.** Starting Live coach while a recording runs asks before it switches.
- **First start.** The .dmg app downloads the speech model once (progress, resume, checksum,
  retry), measures how fast the Mac transcribes and picks the model from that. On a Mac too slow
  for live transcription, **Live coach** opens the notetaker and says why.
- **Calendar names.** With "Use calendar for names" on, a new recording is named after the
  matching calendar item.
- **Summaries and AI services.** A summary (short, full or action items) needs an AI service.
  You can add several, each with its own key, in the settings window; a recording can choose
  its own when it starts, or none. Without one, only the transcript exists.
- **Downloads.** Transcript as .txt, .md or .docx, summary as .md or .docx, and the audio mixed to one file.
- **Demo.** "Show me what it does" replays a short sample call, in English or Dutch, through the dashboard.

---

## Before the call

Before you click Start Call, you fill in a short setup via the dashboard:

- **Client** (optional): pick an existing client folder from a list. The prospect
  company, industry, glossary terms, and privacy setting for that client come from
  its `klant.yaml` file, so you don't retype them for a repeat conversation. See
  "Client folders" below.
- **Prospect name and company name** for the report (filled in automatically when
  you pick a client, or typed by hand otherwise)
- **Language** (English by default; Dutch or German as a setting): the router uses that language's pain point routes
- **Transcription backend** (whisper.cpp is the default on macOS and Windows; mlx-whisper and parakeet are Apple Silicon options, and Groq is an opt-in that sends audio off the machine)
- **Modules on/off**: talk-time, detection, suggestions, summary. Detection is
  the AI master switch: with it off the call still records, transcribes and
  tracks talk-time, but no pain points, objections or buying signals are
  detected. Some presets turn it off on purpose — `discovery` and
  `coaching_only` are coaching-only by design — so the dashboard shows a
  standing indicator whenever detection is off for this call, on the setup
  screen and during the call. You should never have to wonder why nothing is
  appearing.
- **Context document** (optional): upload a PDF or text file with background information
  about the prospect. Suggestions take it into account (suggestions need an LLM provider).
- **Per-customer vocabulary** (optional): hotwords for names and terms the speech model should
  expect, checked against its prompt budget with `scripts/render_vocabulary.py`.
- **Preset** (optional): save a combination of settings as a preset for
  recurring conversation types.

Click **Start Call** when you're ready. The system preloads the Whisper model
(5 seconds of warmup for the default large-v3-turbo model) and starts listening.

If you would rather check everything is ready before the prospect joins, run
the preflight from the repo:

```bash
bash scripts/oncue_chain.sh check
```

It reports, per line, whether the backend is up and which checkout owns it,
whether your venv carries every command this version declares, whether an MCP
host is registered, whether exactly one meeting app is running
(that gates automatic call start, not the tap itself, which follows the whole
system output mix), whether
detection will be on for the next call, and whether the log files are writable.
Anything that is not OK comes with the command that fixes it. `up` does the
same and then starts what is missing, so the only thing left for you is
starting the call itself.

### Client folders

A client folder is a folder on your own machine (under the configured
`KLANTEN_ROOT`) that can optionally hold a `klant.yaml` file naming the
client's company, industry, contact people, and glossary terms, so you don't
retype them every time you talk to the same client. `klant.yaml` can also set:

- A **privacy ceiling** (`local`, `tenant`, or `public`): if the LLM provider
  or the transcription backend configured for this install is more permissive
  than the client allows, the call is refused before anything is captured, rather than silently sending
  that client's conversation somewhere it shouldn't go.
- A **retention window** for that client's own sessions, separate from the
  global retention setting.

Every call linked to a client is archived into a `gesprekken/` (conversations)
subfolder inside that client's folder, so a client's call history lives
together with everything else you keep about them. Deleting a session (the
GDPR purge, see [PRIVACY.md](PRIVACY.md)) removes only that session's own
archived conversation and its own saved notes — never another session's.

If your client folder lives inside a folder that a cloud-sync app (iCloud
Drive, Dropbox, or a similar service) watches, the setup screen warns you: the
content in that folder — including transcripts and contact names — will be
synchronized to that cloud service. This is a warning, not a block; the choice
of where to keep client folders stays yours.

A client folder without a `klant.yaml` keeps working exactly as before: you
type the company name by hand. Client folders are a Free-tier feature.

---

## During the call

### Optional: presentation (Pro)

The presentation screen is a Reveal.js deck you can screen-share. Putting case slides
into it during the call is Pro (`presentation.dynamic_slides`). The notetaker and free
live coaching need only the dashboard, so one screen is enough.

### Coaching dashboard (for you only)

Only you see this screen. Four panels:

**Talk-time bar (top)**

A color-coded bar shows the speaking ratio over the last 2 minutes:

- Green: you're within the target ratio for this phase
- Orange: 5-10% outside the target
- Red: more than 10% outside the target

The bar has a subtle breathing animation when things are going well, so you can
follow it in your peripheral vision without giving it attention.

If you speak continuously for longer than 76 seconds, a subtle
notice appears: "Time to listen". After 5 seconds it disappears again. There is no
sound, no pop-up, no distracting animation.

Phase targets are:

| Phase | You speak | Goal |
|---|---|---|
| Discovery | 30-40% | Listening, asking questions |
| Pitch | 60-70% | Explaining your proposition |
| Closing | 40-50% | Reaching a conclusion together |

You switch between phases manually via the buttons in the dashboard. Automatic
phase recognition is LLM-based and off by default (`AUTO_PHASE_DETECTION`). Separately,
detections follow the phase of the call: in the first two minutes low-confidence matches are
dampened, and scheduling talk ("next week", clock times) cannot produce buying signals.

**Detections (center-left)**

Each time a pain point or objection is recognized, a card appears:

- Category (for example "Quoting process") with a confidence score
- The exact spoken sentence that triggered the detection
- Which case slide was injected (Pro presentation automation only)
- Timestamp

Pain point categories (English default, 12 routes): quoting process, capacity,
cross-sell, lead generation, knowledge access, customer service, manual work, data
quality, reporting, onboarding, compliance, cost. Objection categories (5): price,
timing, competitor, scope, authority. Dutch and German lists apply with that call language.
Detection is a local embedding router and needs no LLM.

You can add your own categories via `config/pain_points_en.yaml` and
`config/objections_en.yaml`, or pick a preset (`PRESET=coach`, `recruitment`, ...).

**Live transcript (center-right)**

The transcript of the conversation appears in real time with speaker attribution
(You / Prospect). The text scrolls along automatically.

Latency from speech to visible transcript: measured p50 is 2.2-4.4 seconds per
3-second chunk (see [BENCHMARKS.md](BENCHMARKS.md)).

**Summary and suggestions (bottom)**

With an LLM provider configured (none is by default), every 60 seconds a short
summary of the conversation appears, with key moments, and real-time follow-up
question suggestions appear based on the context. Without a key these produce nothing.
For example: For example: if the prospect mentions capacity problems, a
suggestion might be: "How many hours per week does that task take now?"

---

## After the call

Click **Stop & report** in the dashboard. The report is written to
`data/reports/<date>T<time>_<session-id>_report.json`, with a readable
`_transcript.md` next to it (the .dmg app uses `~/Library/Application Support/OnCue/data/`).

The report contains:

- Full transcript with speaker attribution and timestamps
- All detected pain points with confidence scores and trigger sentences
- All detected objections with timestamps
- Talk-time statistics per minute (chart in JSON format)
- Phase progression (when you moved from discovery to pitch to closing)
- Which case slides were shown and when
- Summary, key moments and an "Open questions" block (these need an LLM provider)

The report is available as a JSON file and as a readable Markdown document, and the
report page has a **Download PDF** button (the browser's print-to-PDF).

**Processing the transcript afterward**

Per-person speaker labels come after the call: `scripts/post_process_call.py` labels a
recording's speakers locally. It uses sherpa-onnx, which needs no token, for two
speakers or fewer, and pyannote (with a Hugging Face token) for larger groups.

---

## Privacy

By default audio and transcript stay on your computer. See [PRIVACY.md](PRIVACY.md) for
what leaves the machine per task, redaction limits, the GDPR and the AI Act.

---

## Free and Pro

The one tier table is in [FEATURES.md](FEATURES.md#tier-matrix).

---

## Minimum requirements

**macOS (main platform):**

| Requirement | Minimum | Recommended |
|---|---|---|
| macOS | 14.2 (Sonoma) | 15.x or newer |
| Mac | Apple Silicon (M1/M2/M3/M4) | M4 24 GB RAM |
| RAM | 8 GB | 16 GB |
| Screens | 1 | 1 (2 for the Pro presentation) |
| Audio routing | AudioTee (default, whole-system tap, macOS 14.2+) | AudioTee |

**Windows:**

| Requirement | Minimum | Recommended |
|---|---|---|
| Windows | 10 (build 2004+) | Windows 11 |
| CPU | 64-bit, sufficient for whisper.cpp in real time (no GPU needed) | Newer multi-core CPU |
| RAM | 8 GB | 16 GB |
| Screens | 1 | 1 |
| Audio routing | WASAPI loopback via `soundcard` (automatic, no virtual device needed) | — |

Windows is experimental: transcription runs only via whisper.cpp
(mlx-whisper is Apple-only and therefore not available on Windows), and
telephony capture (`CallTapStream`, the iPhone-relay/FaceTime tap) is not
available — WASAPI loopback cannot isolate a single phone call from the
rest of the system audio. Capture can follow the wrong output device, which
`WINDOWS_ENDPOINT_FOLLOW` (ADR-008) addresses; a live call with detection is not
verified on Windows hardware yet (see [KNOWN_ISSUES.md](../KNOWN_ISSUES.md)).

Linux is on the roadmap but not yet supported.

---

## Installation

- **.dmg app (Mac).** `scripts/build_dmg.sh` builds and signs it and `scripts/release_dmg.sh`
  prepares it for a release (ADR-006); whether a given release carries it is on its release page.
- **One line in Terminal (Mac).** The command in the [README](../README.md#install).
- **Windows.** `scripts\install.ps1`, see [INSTALL.md](../INSTALL.md#windows).

OnCue opens at `http://localhost:8760/`, the library; **Live coach** opens the dashboard.

Run into something? Check [FAQ.md](FAQ.md) or [TROUBLESHOOTING.md](TROUBLESHOOTING.md).

---

## Further reading

- [ARCHITECTURE.md](ARCHITECTURE.md): technical system overview for developers
- [PRIVACY.md](PRIVACY.md): detailed explanation of data, GDPR, and the AI Act
- [USE_CASES.md](USE_CASES.md): concrete deployment scenarios beyond B2B sales
- [INTEGRATIONS.md](INTEGRATIONS.md): audio routing, LLM providers, and extensions
