# Architecture boundaries (enforced)

This document describes the hard architecture invariants of the OnCue project. They are not meant as a "guideline": CI runs `scripts/check_architecture_boundaries.py`, so a PR that crosses a boundary turns red.

## Invariants

| # | Invariant | Why | Check |
|---|---|---|---|
| 1 | **Local-first data plane** | Audio, transcript, embeddings, session DB, and case DB stay on the device by default. No LLM is configured by default (`LLM_PROVIDER=none`), so by default no transcript text leaves. With an LLM configured, the outbound class is PII-redacted transcript text per task (detection windows, a rolling summary of up to 40 lines per minute, live suggestions, and the whole transcript for the post-call report), sent only to the LLM destination the operator configured. A deliberate second class, the opt-in transcription exit, may send raw audio chunks off the machine when the operator selects `WHISPER_BACKEND=groq` or points `WHISPER_CPP_SERVER_HOST` at another host (see "Transcription outbound class" below). A third class, the deep-insight lane (Pro), may send the PII-redacted full session transcript to an operator-configured frontier/enterprise destination (see "Deep-insight lane outbound class" below). | Provider SDKs may only be imported in `core/llm_client.py`. Network-client imports in `src/` are on an allow-list; new network code must be deliberately reviewed. |
| 2 | **BYO-tenant / provider-agnostic** | No hardcoded provider. The app uses `instructor` via `core/llm_client.py`. | Direct imports of `openai`, `google.genai`, `anthropic`, `groq`, `vertexai`, etc. outside `core/llm_client.py` fail. `import anthropic` is forbidden repo-wide. |
| 3 | **Dashboard = vanilla HTML/CSS/JS** | No build step or framework dependency; the hub serves the dashboard statically. | `dashboard/` may not contain `package.json`, `node_modules`, `.jsx`/`.tsx`, or framework references. |
| 4 | **WebSocket localhost-only** | The hub is only reachable on the same machine. | `hub.py`/`hub_core.py` bind/CORS only to `localhost`/`127.0.0.1`; `0.0.0.0`, `::`, and wildcard CORS are rejected. |
| 5 | **Config via `.env` / YAML** | No hardcoded configuration values or secrets in application code. | This invariant is partially automated: the check rejects hardcoded API keys. The rest of the configuration defaults are reviewed manually (see "Non-automated rules"). |
| 6 | **`.vnx-data/` writes stay app-support-scoped** | `.vnx-data/` is a local runtime data directory (local audit log and session state) that only exists on the user's machine — in an installed app under `~/Library/Application Support/OnCue/`, not in shared or external storage. App code introduces no new writes there outside the app-support-scoped creation. | Literal `.vnx-data` in `src/` is forbidden, except in the five legacy modules and the app-support-scoped directory creation in `src/oncue/core/paths.py::ensure_app_support_tree()`. |
| 7 | **No voice profiles: diarization labels stay anonymous per recording** | Speaker diarization produces anonymous labels (`SPEAKER_00`, ...) within one recording, and the next recording starts counting again. No voice embedding is written to disk and there is no database of enrolled voices. A voice database is biometric data, a special category of personal data under GDPR article 9, and explicit consent from a prospect cannot be organised before you call. See "Speaker boundary" below. | `tests/test_speaker_boundary_docs.py` scans the diarization modules and fails on any disk write other than the model-file download. |

## Privacy/cloud spectrum (product positioning)

Invariants 1 and 2 together define a spectrum, not an on/off switch:

1. **No LLM (default)**: `LLM_PROVIDER=none`. The live cues run fully local and no transcript text leaves the device. Default for sensitive/regulated conversations (invariant 1).
2. **Local LLM of the user's choice**: for example `LLM_PROVIDER=ollama` with a model the user runs themselves. The text stays on the machine.
3. **Own cloud tenant**: the user's own Azure OpenAI or Vertex AI tenant and keys, via `core/llm_client.py` (invariant 2). Also cloud, but within boundaries organizations already accept: data stays in their own, managed tenant.
4. **Public provider with the user's own key**: a public API, which is OpenRouter (one key gives access to many models; other providers are a do-it-yourself extension), likewise allowed via `core/llm_client.py` (invariant 2), opt-in when the sensitivity of that specific conversation allows it.

The choice is made **per conversation**, not per customer and not once at installation: the same user can pick tier 1 for a sensitive customer conversation and tier 4 for an internal sales training. Privacy stays the default; cloud is a deliberate, explicit choice, never the silent default. See also `docs/PRIVACY.md` (configurable privacy tiers) and the root `CLAUDE.md` (product positioning).

## Speaker boundary: no voice profiles are stored

Three concepts are easy to mix up. Only the first two exist in OnCue.

| Concept | What it answers | Needs | Status |
|---|---|---|---|
| **Diarization** | Who spoke when, within one recording. | Audio only, a local model (pyannote, or sherpa-onnx with a speaker-embedding model; see `src/oncue/modules/reports/diarize_*.py`). | Built. Output is an anonymous label (`speaker_id`, for example `SPEAKER_00`). Labels are valid inside one recording only. |
| **Speaker assignment per channel** | Which channel is whom. | Two tracks: the microphone is the user, the system audio is the other side. No model, so nothing that can be wrong about a voice. | Built. |
| **Speaker identification** | Which known person is speaking. | A database of enrolled voice embeddings. | **Not built, on purpose.** |

The embeddings that diarization computes live in memory for the length of one run. They are used to cluster segments into anonymous labels and are then discarded. They are not written to the session folder, the session database or any cache. Only the model files themselves (segmentation and embedding ONNX weights) are cached on disk, and those contain no voice data from a call.

### Why a meeting bot can show names and OnCue cannot

A meeting bot joins the meeting as a participant and reads the platform's participant list. That list is metadata from the platform, not voice recognition. A local audio tap has no such list: it only hears audio, so it can say "another speaker" but not "this is the named person".

### Why there is no voice database

A stored voice embedding identifies a natural person and is therefore biometric data under GDPR article 9. Processing it needs explicit consent from the person whose voice it is. A prospect on a sales call cannot give that consent beforehand in a way you can organise, so the product does not build such a store.

### Explicitly not built: enrolling your own salespeople

The defensible variant would enrol only your own salespeople, with their own explicit consent and a fixed retention period, and use the profiles to label their side of a call. This is **not built**. Today the user's side is already known from the microphone channel, so it is not needed. If it is ever built it needs its own ADR and an update of this section and `docs/PRIVACY.md` first.

## Transcription outbound class (opt-in, default off)

Audio is the one data type the LLM seam never sees, so it needs its own documented class. By default transcription is local (`WHISPER_BACKEND=whisper.cpp`, server on `127.0.0.1`). Two operator choices send audio off the machine:

1. **`WHISPER_BACKEND=groq`** (`modules/transcriber/backends/groq_backend.py`, selected in `backends/__init__.py`). Every audio chunk is uploaded as WAV to Groq with the fixed model `whisper-large-v3-turbo`. It requires `GROQ_API_KEY`. The base URL defaults to `https://api.groq.com/openai/v1` and can be overridden with `GROQ_BASE_URL`.
2. **`WHISPER_CPP_SERVER_HOST`** set to a non-loopback address. OnCue starts whisper-server itself and binds it to that address on this machine, so every audio chunk goes over unencrypted HTTP to a local server that listens on a network interface other machines can reach. Audio is not sent to another machine (an address that is not this machine's own cannot be bound), but the open listener is why this is not `local`.

Conditions and limits of this class:

- **Opt-in, default off.** Neither route is active unless the operator sets it. With the defaults, no audio leaves the device.
- **No PII filter on audio.** `core/outbound_policy.py` redacts text only. Audio sent over either route is not redacted.
- **Covered by the privacy ceiling.** The per-client ceiling in `core/privacy_gate.py` also covers the transcription backend, enforced at start-call by `hub_core._enforce_transcription_ceiling` (lane `transcriptie`). `local`: mlx-whisper, parakeet, and whisper.cpp with the server host on `127.0.0.1`, `::1` or `localhost`. `public`: groq, whisper.cpp on any other host, and any unknown backend name. The classification is `outbound_policy.transcription_tier_of`, which reuses the loopback test of `tier_of`. `modules/transcriber/` does not check the ceiling again: it does not receive it, so start-call is the single enforcement point.
- **Not covered by the `core/llm_client.py` seam.** The Groq backend and the whisper.cpp client are on the network-client allow-list of `scripts/check_architecture_boundaries.py`, not behind the LLM seam.

Raw audio on the default path, session recordings, and embeddings stay on the device.

## Deep-insight lane outbound class (Pro, revised 2026-08-04)

Invariant 1 originally stated a single outbound class: *only short, PII-redacted LLM fragments may leave the device.* The detection and coaching tracks (tracks 1 and 2) send PII-redacted per-task text as listed in `docs/PRIVACY.md`, which includes a rolling summary of up to 40 lines per minute and the whole transcript for the post-call report. The deep-insight lane (track 3, Pro; the code does not ship in the open source distribution) is a separate, deliberate, documented second outbound class on top of that and is not smuggled in as a footnote exception.

**What leaves the device under this class.** The full session transcript — not a sliding window, not a fragment — plus prep-docs and, when opted in, earlier transcripts of the same customer. All of it is PII-redacted through the existing `core/outbound_policy.py` seam before it leaves. The destination is an operator-configured frontier or enterprise-grade endpoint: a BYO-tenant cloud (Azure OpenAI / Vertex AI), a public frontier API, or an MCP host the operator connects. The lane never runs against a local-only provider; that is by design, not a gap.

**Three hard conditions, all required:**

1. **Opt-in per conversation.** The lane is off by default and must be turned on for the specific conversation. The same user can run one call fully local (tracks 1/2 only) and route the next through the deep lane.
2. **Default off.** No installation, no preset, no license tier silently enables the deep lane. If the operator has not explicitly opted in for this conversation, invariant 1 behaves exactly as before: only the per-task text listed in `docs/PRIVACY.md` may leave.
3. **Through the existing outbound_policy seam.** Every byte the lane sends goes through `core/outbound_policy.py` (`apply_outbound_pii` / `sanitize_for_outbound`). PII redaction applies on the exit, with the same `cloud_only` default the rest of the system uses. The deep lane adds a new *destination class*, never a new *policy path*.

This revision does not weaken any other invariant. Session recordings and embeddings still never leave the device, and raw audio leaves it only through the opt-in transcription class above. The provider-agnostic and `no-anthropic-sdk` rules (invariant 2) are untouched: the deep lane speaks through `core/llm_client.py` or through the MCP protocol (JSON-RPC), never through a vendor SDK imported elsewhere. With the lane off, the system is byte-for-byte identical to the pre-revision behavior.

**The MCP host as a destination, in both directions (Pro).** When the operator connects an MCP host, the bridge (`src/oncue/mcp_bridge/`) is the exit. Its three read tools — `get_session_brief`, `get_transcript`, `get_detections` — are the outbound direction and carry the class described above, redacted through `core/outbound_policy.py` on the way out. An MCP host counts as a public-cloud destination even when it runs on the same machine, so the redaction is not conditional on the host being local.

`push_insight` is the opposite direction: it originates on the host and lands on the local insights channel. Nothing about it is outbound, so redaction does not apply to it; it is validated against a schema and rate-capped per session instead, and each row it produces is labeled with its origin so an operator can always tell a host-generated insight from an engine-generated one. Invariant 4 still holds throughout: the bridge reaches the hub as a localhost WebSocket client, and the hub binds nowhere else.

The lane, its engine, its dashboard surface, and the MCP bridge all shipped between 2026-08-05 and 2026-09-05 (#169-#178, #202); this document states the invariant they satisfy, and `docs/MCP_BRIDGE.md` documents the bridge itself.

## Trigger delivery outbound class (added 2026-09-06)

A third, independent outbound class: the customer buys OnCue as a *trigger* — local
capture and transcription, and when the call ends the finished report can be handed
to their own automation. `src/oncue/modules/reports/delivery.py` implements
two optional, independent sinks: a directory (including a mounted network share) and
an HTTP endpoint the operator names. Full contract: `docs/MODULE4.md` ("Report
Delivery").

**This class deliberately does NOT go through `core/outbound_policy.py`.** That seam
exists to redact PII before text reaches an LLM/AI provider (the deep-insight lane
above, or any `core/llm_client.py` call). This feature's destination is never an LLM
— it is a directory the customer owns or an endpoint the customer configured, and the
entire point is handing their own automation their own words verbatim so it can act
on them (extract a name, a company, a deal detail for CRM sync). Redacting PII by
default here would defeat the feature the customer is paying for. Redaction for this
payload is instead controlled by the existing `REPORT_REDACT_PII` flag — the same one
already governing the local `data/reports/` copy — so there is exactly one redaction
decision for this data, not two independently-configured ones that could disagree.

**Same three conditions as the deep-insight lane, adapted:**

1. **Both sinks off by default.** `REPORT_DELIVERY_DIR` and `REPORT_DELIVERY_ENDPOINT`
   are unset until the operator configures them. A fresh install writes only the local
   report, byte-for-byte as before.
2. **The code cannot distinguish a LAN destination from a public one**, and does not
   try to. A directory on a mounted network share is, in practice, the customer's own
   infrastructure; an HTTP endpoint could be `http://192.168.1.50:5678/webhook` (an
   n8n instance on the LAN) or a public internet host — the configuration format is
   identical either way. This is an honest limitation, not a gap: the operator is
   trusted to point the destination at infrastructure they control, the same trust
   boundary as a BYO-tenant cloud provider.
3. **Local copy is unconditional and independent of delivery outcome.** The
   `data/reports/` write in `generator.write_report()` happens before either sink
   is attempted (and before the post-call enrichment, which only rewrites it atomically
   with its own fields) and is never rolled back or rewritten by a delivery failure — a failed
   delivery is loud (a logged `ERROR` naming the local report path) and recoverable
   (redeliver manually once the destination is reachable again), never a silently
   dropped transcript.

**Network-client allow-list.** `src/oncue/modules/reports/delivery.py` uses
`urllib.request` for the HTTP sink — the same stdlib-only idiom already used by
`core/measurement_signals.py` and `auth/revocation_cache.py` for simple,
config-driven, timeout-bounded outbound POSTs. It is listed in
`_NETWORK_ALLOWLIST` in `scripts/check_architecture_boundaries.py`.

`src/oncue/core/calendar_ics_fetch.py` uses `aiohttp` to fetch the user's own private ICS calendar link
(Windows, only while "Use calendar for names" is on, and only once the ICS parser registers a handler; until
then nothing is fetched): https only, at most 3 redirects, 20 seconds, 10 MB. It
only reads; nothing from this computer is sent, and the link is never logged. It is on the same allow-list.

`src/oncue/modules/reports/diarize_sherpa.py` uses `urllib.request` for one
purpose: the first-use download of the sherpa-onnx model files from fixed https URLs
(GitHub releases). It is a GET of public model files; no recording, transcript or
speaker data is sent. It is on the same allow-list.

`src/oncue/core/update_check.py` uses `urllib.request`/`http.client` for one
GET to the fixed GitHub releases endpoint, with a five-second timeout and only
`Accept: application/vnd.github+json` and `User-Agent: OnCue/<version>` as headers:
no cookies, no machine or user data, no query string. It runs only when the user
clicks **Check for updates** in the library page (ADR-006 point 7); nothing calls it
at import, at start, on a timer or when a page loads. It is on the same allow-list.

## How the check works

`scripts/check_architecture_boundaries.py` is a deterministic, grep/AST-based gate with no external dependencies. It scans the following paths relative to the repo root:

- `src/` — application code.
- `scripts/` — scripts (only for the provider-SDK rule).
- `dashboard/` — frontend.
- `.github/workflows/ci.yml` — CI integration.

For every violation the script prints a concrete message (`[rule] path:line: ...`) and returns exit code `1`. If everything is green, it returns `0`.

## Marking deliberate exceptions

There are two ways to mark an exception:

1. **Per line** — add a suppression comment on the relevant line:
   ```python
   import some_cloud_sdk  # architecture-boundary-ignore
   ```
   Use this sparingly; every suppression must be explained in the PR.

2. **Per file / library** — add a file to the relevant allow-list in `scripts/check_architecture_boundaries.py`. This is the preferred way for well-argued, recurring exceptions (for example a new module that talks locally to the hub via `websockets`).

3. **Legacy exemptions** — the following files are exempted for the `.vnx-data/` rule because they contain historical hardcoded paths. New `.vnx-data` references in other files fail:
   - `src/oncue/core/session_store.py`
   - `src/oncue/core/audit_ledger.py`
   - `src/oncue/auth/startup_check.py`
   - `src/oncue/auth/email_capture.py`
   - `src/oncue/websocket/hub_auth.py`

4. **App-support-scoped `.vnx-data` creation** — `src/oncue/core/paths.py::ensure_app_support_tree()` creates the subdirectory `.vnx-data/audit` under `resolve_app_support()`. In a frozen `.app` that is `~/Library/Application Support/OnCue/.vnx-data/`, not the repo-root governance directory. The check exempts this specific use within `ensure_app_support_tree()`; all other `.vnx-data` references in `src/` remain forbidden.

## Non-automated rules

Some invariants cannot be reliably checked in full without false positives:

- **Config defaults in dataclasses** — `src/oncue/core/config.py` contains safe default values for env variables. An automatic check on "all literals" would be a false positive here. The check therefore limits itself to hardcoded secrets/API keys.
- **Semantics of network payloads** — the check does not know whether a new `httpx.post()` sends transcript/audio or only does a local health check. That is why network-client imports are put on an allow-list, so every new use is deliberately reviewed.

## CI integration

The check runs as the last step in `.github/workflows/ci.yml`:

```yaml
- name: Architecture boundary check
  run: |
    source .venv/bin/activate
    python scripts/check_architecture_boundaries.py
```

Run locally:

```bash
python scripts/check_architecture_boundaries.py
```

With a different root:

```bash
python scripts/check_architecture_boundaries.py --root /path/to/checkout
```
