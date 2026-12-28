# Setup Expectations (the honest version)

This document says plainly what setting up OnCue takes.
On macOS there are two routes: the `.dmg` app, or the one-line install. Either way a 1.5 GB speech model is downloaded and you grant two macOS permissions yourself.
That's simple, but not magic.

## Two routes

- **The `.dmg` app** ([INSTALL.md](../INSTALL.md#download-the-app-dmg-for-everyone)): download `OnCue-<version>-arm64.dmg` from the release page, drag OnCue to Applications and open it. The release is built, signed with a Developer ID and notarized with `scripts/build_dmg.sh` and checked by `scripts/release_dmg.sh` (ADR-006). A check of the `.dmg` on a clean Mac is still pending. Data and logs live in `~/Library/Application Support/OnCue`.
- **The one-line install**: everything below, inside `~/OnCue`.

## What you get (and what you don't)

### What you do get

- A **one-line installer** (second route) you paste in Terminal (see [INSTALL.md](../INSTALL.md#one-line-in-terminal-the-second-route)), or an AI assistant that follows [INSTALL_WITH_AI.md](INSTALL_WITH_AI.md). It downloads OnCue into `~/OnCue` and ends with the app `~/Applications/OnCue.app`
- On the release route (when a release carries prebuilt programs): no compiler, no Homebrew, no password. A private Python 3.11 (uv) and the Python packages go inside `~/OnCue`
- On the build route (the fallback): Apple's command line tools, Homebrew, Python 3.11 and CMake, and a local build of whisper.cpp and AudioTee
- Automatic checks on macOS version (14.2 or newer) and Apple Silicon
- The speech model download (`large-v3-turbo`, 1.5 GB, SHA-256 checked)
- On the `.dmg` route: that download happens at the first start, with a progress bar
- A status block at the end that says `OK` or `NOT OK` with the fix, for the transcriber, audio capture and the app
- Manual BlackHole routing is not installed. It is an optional fallback you set up yourself (see [INSTALL.md](../INSTALL.md#optional-fallback-blackhole-audio-routing))

### What you don't get

- On the one-line route the app is ad-hoc signed on your own Mac, not notarized. The signed and notarized app is the `.dmg`
- No magic bypass of macOS security
- No guarantee that corporate device policy allows everything

## Realistic time estimate

### First time

- **Release route:** 55 seconds on a fast connection in one measurement. The download of about 2.8 GB dominates: on a home connection expect several minutes, up to about 15
- **Build route (fallback):** about 5 to 15 minutes, longer when Apple's tools and Homebrew must be installed first
- **If permissions/IT policy get in the way:** 30-60+ minutes

### Second time on the same Mac

- About 6 seconds on the release route: nothing is downloaded again

## Who shouldn't do this solo

Don't try this **on your own** if one of these points is true:

- You've never used Terminal before and don't want to paste one line (an AI assistant can do it for you, see [INSTALL_WITH_AI.md](INSTALL_WITH_AI.md))
- You work on a tightly managed corporate Mac (MDM, limited admin rights)
- You're not allowed to install audio drivers or system tools
- You have little time and expect to be "live right now" without any technical steps

In those cases: arrange help in advance from IT or someone with macOS developer experience.

## The permission clicks you can't skip

Apple blocks automatic consent for sensitive permissions. macOS asks the first time you open OnCue.app. If you dismissed a prompt, set it in **System Settings > Privacy & Security**:

1. **Microphone**
- Grant permission to **OnCue** (the `.dmg` app and, on the one-line install, the launcher, which may be listed as `applet`), or to Terminal when you start OnCue from there

2. **Audio Recording** (macOS 14.4+), or **System Audio Recording Only** (Dutch: *Alleen systeemaudio-opname*) on newer macOS
- Needed for the AudioTee process tap (the default audio route). Without this permission the other side of the call is silent, without an error.
- If you manually choose the BlackHole route (`AUDIO_CAPTURE_METHOD=blackhole`): check that the Sound output is set to the correct Multi-Output.

The installer does not open these pages and does not set the toggles for you.

## Clicks, waiting moments, and admin prompts

### Expected manual actions

- 2 permission prompts (Microphone and Audio Recording for AudioTee)
- 1-2 checks in Sound/Audio MIDI Setup (only needed if you choose the BlackHole fallback)
- On the build route only: one click in Apple's command line tools window and one Mac password prompt for Homebrew

### Target number of manual steps

- Aim: **2 permission clicks, no admin prompt** on the release route
- Sometimes more needed on locked-down devices

## What often goes wrong (and why)

### 1. BlackHole isn't in the audio devices

- Cause: cask install failed, security block, or a reboot is still needed
- Effect: the manual BlackHole fallback doesn't work. For the default AudioTee route (which taps the entire system output mix) this makes no difference; it's only a problem if you deliberately want to use the BlackHole route

### 2. The Multi-Output device doesn't exist or has a different name

- Cause: automatic creation failed (API/UI fallback depends on macOS state)
- Effect: only relevant for the BlackHole fallback; audio routing within that fallback is then unstable

### 3. Microphone stays "silent"

- Cause: permission not granted to the right app (Terminal vs iTerm)
- Effect: only system audio or no audio at all

### 4. Whisper model download takes long or seems stuck

- Default model: `large-v3-turbo`, 1.5 GB (1,624,555,275 bytes), one-time
- The `.dmg` app downloads it at the first start and shows the progress. A stopped download resumes from the partial `.part` file; a damaged file (SHA-256 mismatch) is removed and the page offers **Try again**. Recording stays disabled until the model is there
- The one-line install resumes a partial download and also removes a file that fails its SHA-256 check
- Cause of the delay: network speed or Hugging Face throttling. A full disk stops it with "Disk full"
- Effect: the first start finishes later; nothing else is lost

### 5. A slow Mac

- After the first model download OnCue runs a speed check once (four short fixed clips). On a fast Mac nothing changes. On a slower one the installer default may be replaced by the smaller `base` model. If live transcription cannot keep up, "Live coach" opens the notetaker, which records and transcribes after the call, with a **Try live anyway** button (`ONCUE_LIVE_ANYWAY=1`). A model you chose yourself is never replaced. Details: [TROUBLESHOOTING.md](TROUBLESHOOTING.md#problem-slow-mac-live-transcription)

### 6. Start fails / no transcript after start

- Cause: port 8760 taken or an older OnCue still running, wrong output, auto-stop or a tap warning, first-run warmup
- See [TROUBLESHOOTING.md](TROUBLESHOOTING.md)
- Effect: the frontend seems silent or shows an error

## Honest comparison: "Isn't Fireflies/Gong just easier then?"

Yes and no.

### What SaaS tools make easier

- Fast onboarding
- Less local setup
- Less system-permission hassle

### What this stack does better

- Data stays local (or under your own control)
- No vendor lock-in for the core flow
- Full control over routing, models, and logging
- Auditable code + customizable behavior

### Quick comparison

| Topic | OnCue (local) | Fireflies/Gong-like SaaS |
|---|---|---|
| First setup | Harder | Easier |
| Daily use | Fast after setup | Fast |
| Data control | High | Lower |
| Customizability | High | Low to medium |
| Vendor lock-in | Low | High |

## Expectation management per profile

### Profile A: technically skilled (developer / power user)

- Expectation: usually done in one session
- Blockers: permissions, audio naming, model download

### Profile B: sales user with light technical experience

- Expectation: works out with the one-line install, or with an AI assistant doing it
- Blockers: understanding the permission prompts, and (build route) Apple's window and the password prompt

### Profile C: corporate laptop with strict policy

- Expectation: often needs IT help
- Blockers: cask install, driver policy, shell permissions

## What the installer attempts automatically

In order (build route, 9 steps; the release route has 4 to 5):

1. System checks
2. Apple command line tools
3. Homebrew
4. Python 3.11 and CMake
5. Python venv + package install
6. AudioTee build
7. whisper.cpp build and the speech model
8. `.env` base config and data folders
9. The OnCue app in `~/Applications`

Important: "attempts" is the right word. Some macOS components deliberately can't be fully automated.

## What you have to validate manually after the installer

- Does the status block say `Transcriber OK`, `Audio capture OK` and `App OK`?
- Does OnCue.app open on the library, and does a short test recording show both tracks? The first start has finished its setup and the model download
- Does `transcript.md` appear after Stop?
- Are you using the manual BlackHole fallback? Then check that output is set to "OnCue Output" (or your equivalent). On the default AudioTee route this doesn't apply.

## When you should ask for help right away

Ask for help if one of these is true:

- You've been stuck on the same step for >30 minutes
- You keep getting permission errors despite the toggles
- BlackHole doesn't appear, even after a restart
- OnCue won't start or stops immediately (`data/logs/launcher-server.log` on the one-line install, `runtime.log` and `recorder.log` in `~/Library/Application Support/OnCue/data/logs/` on the `.dmg`)
- Corporate policy blocks Homebrew or Apple's command line tools (only the build route needs them)

## What info to include when asking for help

Send this along right away, it saves a lot of time:

- macOS version: `sw_vers -productVersion`
- Device type: `uname -m`
- The newest install log from `~/Library/Logs/OnCue/`
- Latest log lines: `tail -n 100 ~/OnCue/data/logs/recorder.log` (`.dmg`: under `~/Library/Application Support/OnCue/data/logs/`)
- Exactly what you've already tried

## Phone calls (iPhone relay)

The default audio route (AudioTee) taps your Mac's entire system output mix (`tap_all`) through a Core Audio process tap. You don't have to select a meeting app and it doesn't matter which or how many apps are open. BlackHole (a virtual audio device) is a manual fallback you can choose yourself. Both routes work for Teams, Zoom, and other video apps that send their sound through the system output.

A real phone call doesn't. If you call via the iPhone relay (Continuity) or FaceTime audio, the caller audio bypasses the normal system output, going straight through macOS's telephony daemon `avconferenced`. Neither the AudioTee system tap nor BlackHole hears that prospect then. This is the well-known reason a call with a Bluetooth headset previously produced no prospect transcript.

The solution is a different kind of process tap: instead of tapping the system output or an audio device, the copilot taps the audio of the `avconferenced` process itself via Core Audio process taps (macOS 14.2+, the same API as the default AudioTee route). That brings the prospect stream back without routing tricks. This is a Pro feature (`audio.calltap`).

**The switch:** set `PROSPECT_SOURCE=audiotee_call` in `.env`. The default stays `blackhole` — which here means "just use your normal video-call route" (the default AudioTee system tap or the manual BlackHole fallback). With a Pro license, automatic call start on a phone or FaceTime call picks `audiotee_call` by itself. You can also pass the choice per conversation via the `prospect_source` field in the start_call config.

**What you can do in this mode:**

- Use a Bluetooth headset. The tap sits on the telephony process, not on your output device, so Bluetooth's A2DP/HFP profile switch no longer matters.
- Open the tap before the call. It then delivers silence (no error) and fills up as soon as the call begins.

**What you need:**

- The AudioTee binary at `AUDIOTEE_BINARY_PATH` (default `./bin/audiotee`) — the same binary as the default system-tap route, part of the OSS/Free install (placed from the release on the release route, built by `install.sh` on the build route).
- Microphone and system audio permissions, just like for the AudioTee/BlackHole route.
- An active call process (`avconferenced` runs as soon as you make a call). If it isn't running, the copilot reports that via an `audio_warning` instead of crashing.

**Note:** an idle `avconferenced` delivers a silent but running stream. The check for that idle call tap counts chunks, not volume, so don't expect a warning if you open the tap and aren't calling yet. The normal system tap is different: it warns when exact zeros follow earlier signal (30 seconds) and reconnects up to 3 times.

## Summary in one sentence

This is a powerful local setup that requires realistic manual steps; with the installer and these docs it's manageable, but not "friction-free".

## Recommended flow (short)

1. Install the `.dmg`, or paste the one-line install in Terminal (see [INSTALL.md](../INSTALL.md))
2. Open OnCue. It opens on the library of recordings; on the first start it walks you through a short setup and downloads the speech model
3. Click Allow on the macOS permission prompts, then press **Record**
4. Record 30 seconds, press Stop and check that `transcript.md` appears (`data/sessions/<time>/`)
5. If something is broken: go to `docs/TROUBLESHOOTING.md`

## Finally: why this honesty

Here I deliberately choose trust over marketing language.
If something is manual, I say so.
If something is fragile, I call it out.
If something isn't "one-click" yet, I don't pretend otherwise.

That may make onboarding less glossy, but it makes it predictable.
And predictable wins in the long run.
