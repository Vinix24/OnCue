# ADR-011: The shell is the app

Status: Proposed

Date: 2026-11-22

## Context

`OnCue.app` is today a Python bundle. `setup_app.py` names the Python launcher as
`CFBundleExecutable`; that launcher starts the server, starts a separate recording bar and
opens the front door in the default browser. The bundle has no main menu, no Edit menu and no
Dock reopen handler. Closing the browser tab does not close the app, and clicking the Dock
icon does not bring the UI back. In a full-screen call the tab is hidden, so the first screen
the user sees is a browser page they cannot reach.

The product decision of 22-11 is that OnCue becomes its own Mac app; the launch waits for it
because the first impression counts more than the date. The packaging preview in PR #454
proved that a window can host the pages, but it also showed the cost of a second runtime, a
second Python entry, hide-on-close and link routing. The product owner rejected that approach;
only its lessons are reused.

What must not regress: the bar's behaviour (ADR-001), the one-recording rule (ADR-005), the
consent lifecycle (ADR-004, ADR-007), the localhost-only data plane, the export/bundle gate
(ADR-006), and the source-install and Windows browser paths.

## Decision

1. **One bundle, one identity.** The bundle identifier stays `nl.vincentvandeth.oncue`.
   `Contents/MacOS/OnCue` becomes the Swift shell; the Python entry moves to
   `Contents/MacOS/OnCue-runtime` and is started by the shell as a child. The macOS grants
   attach to the bundle identity, so they survive the change of main executable.

2. **The shell owns the visible surface.** The shell executable holds the app icon, the Dock
   icon, the menu bar, activation policy `.regular`, and every window: first start, library,
   settings, consent, the silence question, the bar and the offline card. It is the process
   macOS attributes the microphone and audio-capture grants to (the responsible process).
   Under the hardened runtime the shell and the runtime both carry
   `com.apple.security.device.audio-input`; the bundle's `Info.plist` carries
   `NSMicrophoneUsageDescription` and `NSAudioCaptureUsageDescription`, because the shell asks
   for microphone access and the runtime captures.

3. **The runtime is the engine and outlives the shell.** The Python child keeps the server and
   the audio engine. It opens no browser and starts no bar. It writes an endpoint file with
   the port it listens on (atomically, through `core/server_endpoint.py`) and prints the same
   port in a readiness handshake; the shell reads one of those and never assumes a port. The
   shell parses no page to decide something; a missing or malformed answer is an error state,
   never a pass. The runtime watches the shell's pid with the existing `ParentWatch` liveness
   rule: if the shell dies during a recording, the runtime finalises the recording the normal
   way (stop, persist the pending transcription) and keeps serving. Discovery runs before any
   spawn, so a restarted shell attaches to the live runtime from the endpoint file instead of
   starting a second one.

4. **One executable, two modes, one default flip.** The existing `OnCueBar` executable target
   grows in place into the shell. There is no second executable and no shared UI library
   target. In the end state it runs bar-only mode when `--bar-only` (argument) or
   `ONCUE_BAR_ONLY=1` (environment) is set, and shell mode otherwise. The shell mode is added
   behind an explicit `--shell` argument (or `ONCUE_SHELL_MODE=1`) first, so the existing
   executable's default and every standalone caller keep working. One later PR, A6, flips the
   default to shell in the same change that migrates the callers: source and tarball installs
   keep the standalone `OnCue Bar.app`, built from the same executable in bar-only mode, and
   the bundle's `LSEnvironment` carries `ONCUE_BAR_ONLY=1` so a double-click is bar-only
   without an argument.

5. **The bar is a window of the shell in the installed app.** Outside the installed app the
   standalone bar keeps its ADR-001 behaviour: its own process, its own bundle id
   (`nl.vnxdigital.oncue.bar`), its own hotkey registration.

6. **One owner per mode.** Installed app = the shell owns the bar panel, and the server's
   `BarSupervisor` is disabled when `ONCUE_SHELL=1`. Start from source and the tarball = the
   one server's `BarSupervisor` owns and supervises the standalone bar; the launcher no longer
   starts it. Two bars never run in one mode. For the installed Mac app, `LoginItemController`
   uses `SMAppService.mainApp` (macOS 13+) to register or unregister the running app bundle.
   Its `setEnabled(_:)` method returns a plan based on the status read after the operation;
   registration errors propagate. Pending approval directs the user to System Settings >
   General > Login Items. A missing service or unknown status never counts as success.
   Settings > Appearance exposes “Open OnCue at login” only in the Mac shell, through one
   controller owned by `ShellAppDelegate`. The switch is on only for native `enabled` status;
   approval offers the Login Items pane, activation re-reads status, and failures leave it off.
   A missing installed bundle disables the row. This choice never uses server settings or
   localStorage and is separate from automatic call detection in Settings > Recording.
   The shell recognizes the login Apple event, so no library window opens at login; a manual
   launch opens the library. The explicit `--login` argument remains supported. The Python
   login item for source checkouts is unchanged.

7. **Two waves, one launch.** Wave A lands the shell, first start, permissions, library,
   settings and packaging on today's two-route setup. Wave B (after the one-server plan's P7)
   moves discovery to the one-server contract and adds the consent and silence windows. The
   public launch waits for both; the app never ships with a second-port contract it would
   have to delete a release later.

8. **Windows and macOS-from-source keep the browser.** On Windows, `python -m oncue`
   serves the app and the first-start wizard is a centred card in the page; the system-audio
   row says no permission is needed. On macOS from source the documented path is the browser
   plus the standalone bar. No shell is built, shipped or required there.

9. **A permission status is read without recording and is fail-closed.** Microphone status
   comes from `AVCaptureDevice.authorizationStatus(for: .audio)`, and it counts for the
   recorder row only after a signed shell → runtime → capture check has shown that macOS
   attributes the grant to OnCue. The browser permission never counts: it describes the page,
   not the recorder. System audio has no public preflight, so a short probe through the
   existing tap is the only honest read. A silent tap is not evidence, because a denied tap
   delivers silence: the wizard plays a short tone through the system output and `granted`
   requires **non-zero samples**, not a ready line. A timeout, zero samples, empty output or
   an unrecognised failure is `unknown`, never green. One capture owner: the probe defers
   while a recording or the voice test runs, and non-zero system audio seen during a real
   recording can supply evidence. The first-start card silently re-reads microphone status on
   app activation and every five seconds while visible; polling stops when the card is hidden
   or left. System audio uses the tone and guarded tap endpoint only on explicit request or
   native app activation after the first check or opening its Settings pane, never on the poll.
   Each system-audio recheck replaces a stale grant with current evidence; silence or an
   unreadable runtime state never keeps a green status.
   During a recording the card starts no tone or probe and retains the last known audio status
   internally with a visible "checking" state. A capture-lock deferral does the same.
   The setup card owns its polling lifetime through the existing native bridge and monitor;
   the library's microphone monitor remains independent. Done never claims an unproven grant.

   The first-start permissions card opens System Settings through the native bridge:
   `microphone` opens Privacy & Security > Microphone (`Privacy_Microphone`), and
   `system_audio` opens Privacy & Security > Screen & System Audio Recording
   (`Privacy_ScreenCapture`). Only these exact keys are accepted; missing or unknown keys
   are refused. Opening a pane does not establish a permission grant.

10. **Consent and silence are windows of the shell.** The shell is a dumb host for the
    consent prompt: the server owns the prompt lifecycle, the offered layers and the
    `prompt_id`; the bar page remains a fallback and the first valid answer wins. For the
    silence question the policy has one owner, ADR-010 point 5: without Live coach the
    120-second auto-stop stays and asks nothing; with Live coach, the silence clock starts
    only after the first speech on either track. Then 10 minutes of silence on
    both tracks asks "The recording is still running. Keep recording?", and no answer within
    2 minutes stops, keeps and transcribes the recording. After Keep the question does not
    come back for that recording. The pending or resolved state lives on the server and survives
    a reconnect; the shell only displays it and forwards `POST
    /api/recording/silence-answer`.

11. **Accessibility and keyboard are part of each control.** Every PR that creates a control
    ships its VoiceOver role and label and its keyboard handling; there is no later
    accessibility pass. The Edit menu is itself an accessibility feature. The palette is
    applied by the separate palette PR for the web pages; the shell's own windows use the
    system appearance.

12. **The minimum macOS is 14.2**, the Swift package floor and the audio-tap floor. There has
    not been a public release on an older floor, so no user loses support.
    Changed on 28 December 2026: the minimum is macOS 15. The bundled Python needs expat 2.6, which macOS has from 15.0 (OI-186).

13. **What changes in accepted records.**
    - **ADR-001**: in the installed app, point 1 changes (there is no separate embedded
      `OnCue Bar.app`; the shell is the bar), point 3 changes (the bar's logo opens the
      library window, not a browser tab), point 5 changes to one owner per mode (installed
      app = the shell; source and tarball = the one server's `BarSupervisor`), and point 8
      changes (the bar's Quit goes through the shell's `QuitCoordinator` and app termination
      instead of the launcher pid file). Points 2, 4, 6, 7, 9, 10 and 11 stay; ADR-010
      changes point 12. Source and tarball keep ADR-001 as written.
    - **ADR-006**: point 3 changes (the .app entry is the shell, and the notetaker is the
      runtime it starts, not the entry) and point 11 changes (the embedded bar and
      `embed_bar.py` are replaced by the shell; signing still goes inside-out). Points 1, 2,
      4-10 stay.
    - **ADR-010**: point 5 changes (the silence policy above: no question without Live coach,
      10 minutes with it, 2 minutes to answer, Keep once per recording, pending/resolved state
      across a reconnect), point 7 changes (the shell boundary is now specified by this
      record), and point 8's ADR-001 bullet changes to bar ownership per installation mode.
      Points 1-4 and 6 stay.

## Alternatives considered

- **Keep the Python main executable and open a browser.** This is today's state; it fails the
  product decision and hides the UI during a full-screen call.
- **A second runtime behind a WebView shell, as the #454 preview.** Rejected by the product
  owner: two runtimes, two Python entries, hide-on-close and link routing cost more than they
  give.
- **A second Swift executable target plus a shared UI library target.** Rejected on 22-11 as
  over-engineering: the same executable in two modes keeps one code path and one bar
  implementation with no library to keep in sync.
- **Drop the standalone bar for source and tarball installs.** Rejected: it regresses the
  source path for no gain.
- **Ship the shell before the one-server P7.** Rejected: the consent prompt lives on a second
  origin today, so the shell would discover two servers and merge two websockets, exactly the
  contract P7 deletes.

## Consequences

- **Positive:** one app identity; the TCC attribution stays with the bundle; the UI survives a
  full-screen call; no browser tab on macOS; one executable and one bar code path; fewer PRs
  than a second-target design.
- **Risks:** TCC may attribute a grant to the child runtime instead of the shell; A2's signed
  attribution gate proves it before any permission UI is built and acceptance L repeats it
  across a login, and if it fails the one-line fallback is moving capture into the shell
  (Swift; substantial). The assembled bundle must sign and notarize two Mach-O executables
  inside-out; the macOS floor rises to 14.2; a server failure must show the offline card,
  never a WebKit error page or an assumed "complete".
- **Follow-ups:** ADR-010 (the one server) supplies the one port and consent origin the shell
  uses in Wave B; the plan's Wave B PRs switch discovery and add the two windows; each PR
  updates the documents its behaviour changes (ADR-079).

## References

- Plan: the implementation plan, kept outside the public repository
- Related records: ADR-001 (recording bar), ADR-004 (consent and one route), ADR-005 (one
  recording, notetaker first), ADR-006 (macOS packaging), ADR-007 (autostart and permissions)

## Implementation status (2026-12-08)

This section records what is merged; the decision above is unchanged, and the status line stays "Proposed" until the real-device acceptance has passed.

**Built**
- Points 1 and 4: `OnCue.app` carries the Swift shell as `Contents/MacOS/OnCue` and the Python entry as `OnCue-runtime` (`scripts/assemble_shell_app.py`). The executable starts shell mode unless `--bar-only` or `ONCUE_BAR_ONLY=1` asks for the bar (`native/oncue-bar/Sources/OnCueBarCore/ShellMode.swift`); source and tarball installs keep the standalone bar.
- Point 2: the shell has windows for first start, library, settings, consent and the silence question (`native/oncue-bar/Sources/OnCueBar/*WindowController.swift`), a main menu and a Dock reopen handler.
- Point 3: the runtime writes `run/server.json` (`src/oncue/core/server_endpoint.py`) and the shell finds the one server through it, not through the old run files.
- Point 6, login item: `LoginItemController` registers the installed app through `SMAppService.mainApp`; "Open OnCue at login" is an explicit setting in the shell's Settings and a start at login opens no window. The Python login item for source installs starts the one server.
- Point 8: Windows and macOS from source keep the browser; the launcher opens the library at `http://127.0.0.1:8760/`.
- Point 10: the shell hosts the consent window and the silence window; the server keeps the prompt lifecycle.
- The shell saves downloads through a save panel and opens file inputs through an open panel (`ShellWebView.swift`), so the library's download and import buttons work in the app.
- The app opens in the library with the Record button and the recording bar. A **Live coach** button switches the layer on and opens the dashboard; the recording is never restarted. While the coach stays on, **Open coach screen** leads back to it, and the dashboard's Transcription button switches it off.

**Not yet confirmed from the repository.** Point 6 says the server's `BarSupervisor` is disabled when `ONCUE_SHELL=1`. The shell sets that variable for the runtime, but no code under `src/` reads it; the runtime starts a bar only when its executable exists (`BarSupervisor` in `src/oncue/server/lifecycle.py`), and the assembled app nests the bar under `Contents/Helpers/`, not under the `bin/` path the runtime looks in. This record leaves that point as written until it is verified on a built bundle.

**Not yet shown.** The signed and notarised .dmg on a clean Mac, the TCC attribution across a login (acceptance L) and the physical Windows run have not run. They are pending.
