# ADR-010: One server, one port, Live coach as a layer

Status: Proposed (accepted when the one server is on main and the real-Mac acceptance passes)

Date: 2026-11-22

## Context

ADR-005 fixes one recording per call, the notetaker as the base and the sales assistant as a
layer, and one server. It leaves how the notetaker server and the hub are merged to the plan
of the library track (the implementation plan, kept outside the public repository).

Today OnCue is two programs that can record the same call:

- `scripts/record_server.py` on port 8780 (`RECORDER_PORT`), with its own `FastAPI` app, state,
  `RecorderEngine` and transcription queue;
- `python -m oncue` on port 8760 (`WS_HUB_PORT`), with the hub and an orchestrator whose
  transcriber, talk-time, detector and reports modules each open their own audio capture.

The launcher switches between them by re-executing the app, and ADR-004 points 7 and 8 keep
them apart with a switch and run files. ADR-004 point 1 forbids an automatic stop. ADR-001
gives the bar to the notetaker route only, started by the launcher. ADR-007 fixes the
autostart layers, `offered_layers` and the license rules.

This record settles the irreversible parts before the implementation PRs, as the plan-gate
review (F1-F10) and the product owner's decisions of 22-11-2026 require. It references the
accepted records instead of restating them.

## Decision

1. **One process, one port: 8760.** `python -m oncue` starts one `FastAPI` app that
   serves both route sets, owns one `AppState` and one `RecorderEngine`, and runs one
   lifespan. The notetaker's port moves to it. **8780 is gone, not redirected**; one program on
   one port means exactly one socket. `RECORDER_PORT` is no longer read; a non-default value is
   logged once as ignored. `scripts/record_server.py` stops being a runner: its helpers and
   router move into `oncue.notetaker` first, then the file and its launcher entry are
   removed. There is no deprecation shim and no second entry point. 8760 is chosen because the
   hub's consumers (module URLs, the MCP bridge, the Windows install, the architecture
   checker) are spread over more configuration than the notetaker's, which all take a port
   argument or a relative URL.

2. **Three lifetimes, kept apart.** The **recording** lifetime is the engine, its WAVs, the
   `.recording` owner file, metadata and markers. The **layer** lifetime is the Live coach
   tasks and their audio subscriptions. The **report** lifetime starts at the first layer
   enable in a recording and ends when the recording finalises. `coach/off` ends only the
   layer: it never finalises, resets or clears the recording or the report, and it keeps the
   session id. One recording has **one** report, covering the coached spans and stating so;
   `transcript.md` covers all recorded audio. Transcription is persisted with a marker and
   enqueued **before** any report work; a report timeout or failure never skips it. Normal
   stop and shutdown use one finalisation sequence, and two overlapping finalisations of the
   same session produce one stop, one marker and one report.

3. **Consent to record and the cloud choice are separate.** Consent is recorded once, at the
   recording start, with the recording's session id. Under `CONSENT_TIER=strict` the recording
   start is refused without a recorded Yes. The layer captures no audio of its own and asks no
   second consent. The **per-conversation cloud-processing choice** is made and recorded when
   the layer is enabled, validated against the privacy ceiling; consent to record never settles
   it. ADR-007's layers, `offered_layers`, refusal of an unoffered layer and license
   revalidation immediately before a recording are consumed unchanged; the one server owns
   their enforcement in one policy object.

4. **One collision-safe session id.** The id is `<YYYYmmdd-HHMMSS>-<6 base32 chars>`, created
   with an exclusive `mkdir` and retried on collision; the start fails closed if no id can be
   created. The same id is the session folder, the report file, the audit record, the local
   session stores and the API path. Both existing id validators accept the new shape, and old
   UUID-keyed folders and reports stay readable without a migration. **No central-DB table
   changes and no migration.**

5. **Auto-stop and the silence question.** Without Live coach, the existing 120 s silence
   auto-stop stays exactly as it is, with no question. With Live coach on, the silence clock
   starts only after the first speech on either track. After 10 minutes of
   silence on both tracks the server asks "The recording is still running. Keep recording?" /
   "De opname loopt nog. Doorgaan?" with Keep recording and Stop. No answer within 2 minutes
   stops the recording, which is kept and transcribed as usual. After Keep the question does
   not come back for that recording; a new recording starts fresh. The pending or resolved state
   lives on the server, in `/status` and on the websocket, and survives a reconnect; it is
   answered from any view. It is shown in the macOS app shell (or the bar/page when the shell
   is not running). This is the one named exception to ADR-004 point 1's "no automatic stop":
   it is a silence safety net, not an end-signal stop, and it ends with the recording kept and
   transcribed.

6. **A temporary legacy exception with a mechanism.** An already-shipped old build cannot be
   taught a new refusal. During the upgrade window the new server therefore (a) owns 8760, so
   an old build started later cannot bind it; (b) holds an advisory lock on
   `data/run/one-server.lock`, so a second new server refuses; (c) runs **one** read-only check
   at startup: if an old `data/run/*.json` names a live pid whose port answers, the new server
   refuses to start with a clear message naming the old instance and how to stop it; and (d)
   the installer retires the old login item, the old plist, the old app bundle and the old run
   files. There is no periodic check, no warning field in `/status` and no bar or shell UI for
   it. An old copy started from outside those paths can still record on 8780 after the new
   server started; the new server cannot stop it. That residual risk is named in the plan and
   acceptance I. The check is removed in the first minor release after the release that ships
   this server; until then it is the only read-only part of ADR-004 point 8 that stays.

7. **macOS app shell boundary.** On macOS the signed `OnCue Bar.app` grows into the app shell
   that hosts OnCue's windows; no browser opens at login or at first start on macOS. The one
   server exposes the pages, the socket events and the endpoints the shell needs (the library,
   the recorder page, the bar, the dashboard, the consent prompt with `offered_layers`, and
   the silence question). The shell itself is a separate track (`app-schil`) and is out of
   scope here. The browser remains the route on Windows and for starting from source.

8. **What changes in accepted records.**
   - **ADR-001**: point 5 changes from "the launcher starts the bar and writes both pids" to
     one owner per installation mode: "the server owns and supervises the bar" when starting
     from source and in the tarball, and "the shell owns the bar" in the installed macOS app,
     where `BarSupervisor` is off under `ONCUE_SHELL=1` (ADR-011); point 12 changes from "the
     copilot route gets no bar" to "the bar serves the one server". Points 2-4, 6-11 stay.
   - **ADR-004**: points 7 and 8 are superseded when this lands (ADR-005 point 6 already
     schedules that), with the temporary startup check in decision 6 as the named exception.
     Point 1 is qualified by decision 5. Points 2-6 carry over unchanged.
   - **ADR-005**: point 2 is extended — the layer can also be switched on during a recording,
     not only chosen at the start; point 4 (one server) is implemented by this record; point 6's
     "removed in the same change that lands it" is this change, with decision 6's named
     exception.
   - **ADR-002**: no provision changes. Its one recording clock is extended to the live path
     (every published frame carries a recording-time offset).
   - **ADR-007**: no provision changes. It is consumed as written.

## Alternatives considered

**Keep 8780 as a redirect.** A second listener contradicts "one program on one port" and keeps
two URLs to explain; the notetaker's consumers all take a port argument.

**One report per layer session.** Three toggles would give three reports for one call, and the
library would show three summaries of the same conversation.

**Finalise the report when the layer goes off.** It would make coach-off destructive, lose a
second enable's content, and break the promise that the recording and its report survive the
switch.

**A periodic read-only legacy guard.** It adds a timer, a warning state in `/status` and UI in
the bar and the shell for a case the new server cannot control after startup: an old 8780
build started later. The product owner chose one startup refusal instead; the port, the lock
and installer retirement carry the rest, and the residual risk is stated.

**Open a browser for the consent prompt or the first start.** The product owner's answer
(Q9/Q15) makes the signed shell the only macOS UI; a browser page would be invisible behind a
full-screen call and adds a second UI to build.

**Copy ADR-007's layer and license rules into this record.** Two copies diverge; ADR-007 stays
the single owner and this record references it.

## Consequences

- The implementation follows the implementation plan, kept outside the public repository; this record fixes the decisions,
  the plan fixes the sequence.
- Users' 8780 bookmarks move to 8760; the release notes say so once.
- One release carries the startup legacy check; the release after it removes the check, tracked
  as a named follow-up.
- A license that lapses between the prompt and the click costs one extra prompt with only
  `notes`, or one refused enable, not a lost recording.
- The macOS shell is a separate track; until it ships, the bar/page path remains the fallback.
- Acceptance runs on the integrated candidate that contains the login item, the bar/shell build
  and the MCP bridge, not on an earlier cutover build.

## Implementation status (2026-12-08)

This section records what is merged; the decision above is unchanged, and the status line stays "Proposed" until the real-Mac acceptance has passed.

**Built**
- Decision 1: one process, one port. `python -m oncue` serves the notetaker routes, the first-start wizard, the Live coach routes and the hub's WebSocket channels from one app (`src/oncue/server/app.py`), on `WS_HUB_PORT` (default 8760). `scripts/record_server.py` and its launcher entry are removed. Nothing in `src/` reads `RECORDER_PORT`.
- Decision 2: Live coach is a layer switched with `POST /api/coach/on` and `POST /api/coach/off` on a running recording (`src/oncue/server/coach_routes.py`, `coach.py`). The report and transcript lifetimes of this point were not re-verified for this status.
- Decision 4: a new recording id is `<YYYYmmdd-HHMMSS>-<6 characters a-z2-7>`, created without overwriting an existing folder (`new_session_id` in `src/oncue/core/recording_library.py`). Older UUID sessions stay listed.
- Decision 5: with Live coach on, a recording that stays silent on both tracks for 600 s asks whether to keep recording (`SILENCE_ASK_S` in `src/oncue/server/recording.py`; the state is in `/status` and answered with `POST /api/recording/silence-answer`).
- Decision 6: the one startup check against an older instance is `src/oncue/server/legacy_guard.py`, and the one-instance lock is `src/oncue/server/instance_lock.py`.
- Decision 7: the Mac app shell is merged (ADR-011). The browser stays for Windows and for starting from source: `scripts/launcher/oncue-launch.sh` opens the library in the browser.
- Decision 8: ADR-004 points 7 and 8 are marked superseded in ADR-004, and ADR-005 records point 6 as done. The changes to ADR-001 and ADR-002 are not recorded in those files yet; they are left as written.

**Deviations that were merged**
- Decision 1 says a non-default `RECORDER_PORT` is logged once as ignored. No code in the repository logs it; the variable is simply not read.

**Not yet shown.** The test on a real Mac for the one server (the acceptance this record names) has not run. It is pending, as are the signed and notarised .dmg on a clean Mac and a physical Windows run.
