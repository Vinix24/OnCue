# Troubleshooting (macOS and Windows)

Use this document when the setup or a recording doesn't work as expected. The sections for the notetaker and the app come first; the Windows sections are at the end.

**Where the logs are.** The server writes `recorder.log` in `data/logs/`. Under the one-line install that is `~/OnCue/data/logs/`; the `.dmg` app uses `~/Library/Application Support/OnCue/data/logs/`, where the app itself also writes `runtime.log`. A start from `~/OnCue/scripts/launcher/` writes `data/logs/launcher-server.log`. The shell examples below assume the project root (`~/OnCue`) as the current directory; for the `.dmg` app use the Application Support path. They use `grep`, which every Mac has.

<a id="problem-blackhole-verschijnt-niet-in-audio-midi-setup"></a>
## Problem: BlackHole doesn't appear in Audio MIDI Setup

See also FAQ: [The install script fails on BlackHole](FAQ.md#faq-het-installatiescript-faalt-op-blackhole-unidentified-developer)

BlackHole is only the manual fallback route (the default is AudioTee, which needs no audio device). Neither the one-line install nor the `.dmg` installs it: you add it yourself, see [INSTALL.md](../INSTALL.md#optional-fallback-blackhole-audio-routing). If you do not use `AUDIO_CAPTURE_METHOD=blackhole`, skip this section.

**Symptom:** you don't see "BlackHole 2ch" in the input/output lists.
**Diagnosis:** `brew list --cask blackhole-2ch && system_profiler SPAudioDataType | grep -i blackhole`
**Fix:**
1. `brew reinstall --cask blackhole-2ch`
2. Restart macOS
3. Check again in Audio MIDI Setup
**Why this happens:** a driver/cask install isn't always immediately visible without a restart, or was blocked by system policy.

## Problem: Multi-Output Device creation fails (Core Audio error)

See also FAQ: [Which multi-output device should I choose in Audio MIDI Setup?](FAQ.md#faq-welk-multi-output-device-moet-ik-kiezen-in-audio-midi-setup)

**Symptom:** you use the manual BlackHole fallback and the Multi-Output Device could not be created.
**Diagnosis:** `python scripts/create_audio_setup.py --dry-run`
**Fix:**
1. Open Audio MIDI Setup
2. Manually create a Multi-Output Device
3. Name it exactly `OnCue Output`
4. Check Speakers + BlackHole 2ch
**Why this happens:** macOS aggregate device APIs and UI scripting are fragile and depend on permissions, language settings, and OS state.

<a id="problem-microphone-permission-denied-voor-terminalpython"></a>
## Problem: Microphone permission denied for Terminal/Python

See also FAQ: [My microphone isn't detected by OnCue](FAQ.md#faq-mijn-microfoon-wordt-niet-gedetecteerd-door-oncue)

**Symptom:** `scripts/verify_audio.py` shows the mic as SILENT/FAIL despite a working microphone.
**Diagnosis:** `python scripts/verify_audio.py --skip-tone`
**Fix:**
1. Open `x-apple.systempreferences:com.apple.preference.security?Privacy_Microphone`
2. Turn on **OnCue** when you start the app (`OnCue.app`, from the `.dmg` or `~/Applications`). Turn on Terminal (or iTerm) only when you start OnCue from there
3. Quit the app (or Terminal) completely and start it again
**Why this happens:** permission applies per app; a different launcher needs it again. The system-audio permission lives under **Audio Recording** (or **System Audio Recording Only**) on the same page.

## Problem: Whisper model download stalls or fails

See also FAQ: [Script hangs at "Downloading Whisper model"](FAQ.md#faq-script-hangt-bij-downloading-whisper-model)

The speech model `ggml-large-v3-turbo.bin` is 1.5 GB (1,624,555,275 bytes) and is checked against a pinned SHA-256.

**The `.dmg` app** downloads it at the first start, with progress; recording stays disabled until it is done. A stopped download resumes from the partial `.part` file. The start page names the reason and offers **Try again**: "Disk full" (free up space, the model is 1.6 GB), "No connection to the download server" or an HTTP error (check network, VPN or proxy), "Checksum mismatch" (the damaged file was removed and is fetched again).
**The one-line install** resumes a partial file and removes one that fails its SHA-256 check; the status block names the reason, and running the line again fetches the model again.
**Manual:** `python scripts/install_whisper_model.py --model large-v3-turbo`. `ONCUE_MODEL_URL` (a mirror) only works together with `ONCUE_MODEL_SHA256`. Behind a TLS-inspecting proxy the download can fail on certificates, see [KNOWN_ISSUES.md](../KNOWN_ISSUES.md).

<a id="problem-slow-mac-live-transcription"></a>
## Problem: "This computer is too slow for live transcription"

**Symptom:** after the first model download OnCue reports that the computer is too slow for live transcription, or the live transcript lags far behind.
**What happened:** the speed check transcribes four short fixed clips once and measures the real-time factor (processing time divided by audio time). Below 0.5 the model stays. Between 0.5 and 1.0 an installer-chosen default is replaced by the smaller `base` model (when it is installed; the `.dmg` app only has its bundled model, so there it keeps that model). From 1.0 live transcription is advised against; **Record**, which transcribes after the call, is the better route. **Live coach** still opens. A model you chose yourself (`WHISPER_MODEL_SOURCE=user`) is kept. The result is stored, so later starts skip the check.
**Fix:** use **Record**, or set a smaller `WHISPER_MODEL` if live lags. The thresholds are `SETUP_SPEED_*` in `.env.example`.

## Problem: Port 8760 already in use

See also FAQ: ["Port 8760 already in use" — what now?](FAQ.md#faq-port-8760-already-in-use-wat-nu)

**Symptom:** the backend won't start or the log reports a bind/listen error on port 8760.
**Diagnosis:** `lsof -nP -iTCP:8760 -sTCP:LISTEN`
**Fix:**
1. Quit OnCue from the app (the bar's **Quit OnCue**), or run `scripts/launcher/stop-oncue.command` for a server the launcher started
2. If needed, forcefully: `pkill -f "python -m oncue"`
3. Open OnCue again. If an OnCue already runs on the port, the app and the launcher attach to it and open its library instead of starting a second server
**Why this happens:** a previous run or another service is using the same port. Do not use `scripts/start.sh` and `scripts/stop.sh`: they are the old BlackHole-era launcher.

**One server, one port.** 8760 (`WS_HUB_PORT`) is the only OnCue port; port 8780 of earlier versions is gone. When you start from source, the launcher opens the library of the install that already owns the port and does not start a second server; a listener from another folder, or one it cannot identify, stops the launcher with an error. If an older OnCue is still running (a `data/run/notetaker.json` or `data/run/copilot.json` whose process answers), the new server refuses to start and says "An older OnCue is still running (process ..., port ...)": stop that old instance first. If the launcher says "Port ... is in use by a process outside this folder", another program owns the port: set a different `WS_HUB_PORT` in `.env` or stop that program.

<a id="problem-library-import-or-summary-fails"></a>
## Problem: An import or a summary in the library fails

**Symptom:** the library shows "This file type is not supported, or the Mac cannot decode it", "The file is too large to import", "Converting the file took too long", or a summary form does not appear.
**Diagnosis and fix:**
1. mp3 and m4a are converted with macOS `afconvert`, so on Windows only a WAV in the recorder's format (16 kHz, 16-bit, mono) imports. On a Mac, a file `afconvert` cannot decode is refused.
2. Size and time limits: `NOTETAKER_IMPORT_MAX_BYTES` (audio), `NOTETAKER_TRANSCRIPT_IMPORT_MAX_BYTES` (transcript) and `IMPORT_CONVERT_TIMEOUT_S` in `.env`.
3. A transcript import accepts only a Fireflies JSON or Markdown export; anything else is refused whole.
4. A summary form needs a transcript and an LLM provider for the report task. With `REPORT_LLM_PROVIDER` or `LLM_PROVIDER` set to `none` the generation fails and nothing is written. Only one summary job runs at a time; another request gets a "busy" answer and can be repeated.

<a id="problem-dashboard-start-call-mislukt"></a>
## Problem: Dashboard "Start Call failed"

See also FAQ: [The "Start Call" button shows an error](FAQ.md#faq-start-call-knop-geeft-een-foutmelding)

**Symptom:** the setup screen shows a start error right after clicking Start Call.
**Diagnosis:** `tail -n 120 data/logs/recorder.log`
**Fix:**
1. Update OnCue (run the one-line install again, or install the newest `.dmg`)
2. Quit OnCue and open it again
3. Check that the page is opened at `http://127.0.0.1:8760/` (or your `WS_HUB_PORT`)
**Why this happens:** an old frontend/backend mismatch or an outdated API endpoint configuration.

## Problem: No transcription appearing after 30s

See also FAQ: [Transcription doesn't appear (or only after 30 seconds)](FAQ.md#faq-transcriptie-verschijnt-niet-of-pas-na-30-seconden)

**Symptom:** the call is running, but the transcript stays empty.
**Diagnosis:**
- `python scripts/verify_audio.py`
- `tail -n 120 data/logs/recorder.log | grep -iE "transcrib|whisper|audio"`
**Fix:**
1. Wait 30-60s (first whisper warmup)
2. The default AudioTee route taps the entire system output mix (`tap_all`) — you don't have to select a meeting app and no output routing is needed. Check that system audio is actually playing (the other side is audible).
3. If you manually use the BlackHole route (`AUDIO_CAPTURE_METHOD=blackhole`): check that output is set to `OnCue Output` and that BlackHole is receiving audio.
4. Restart the run after the fix
**Why this happens:** usually warmup delay or (on the manual BlackHole route) a wrong output route — not an actual model failure.

## Problem: No audio at all, and I can't tell whether the tap is broken or the room is quiet

**Symptom:** no transcript, no error, no visible log line. "The tap is dead" and "nobody is
speaking" look exactly the same from the outside, and they need opposite fixes.
**Diagnosis:** the transcriber logs one INFO line per stream every 30 seconds during a call:

```
tail -n 200 data/logs/recorder.log | grep "Audio tap heartbeat"
```

Read the `state=` field:

| `state=` | What is true | What to do |
|---|---|---|
| `no_tap` | The tap never opened, or it died mid-call. | Grant the Core Audio process-tap permission (System Settings > Privacy & Security), then restart the call. The same line's `detail=` carries AudioTee's own error text. |
| `attached_no_frames` | The tap is open, but the pipe is empty. An open tap keeps pushing buffers whether or not anything plays, so this is a fault, not silence. | Stop and restart the call. |
| `attached_silent` | The tap is open and frames are arriving, all of them digital silence. The tap is fine. | The call audio is playing on another device (phone, second laptop) or this computer's output is muted. |
| `attached_signal` | The tap is open and has carried audible audio. | Nothing. A quiet stretch here is the conversation, not a fault. |
| `attached_signal_lost` | The tap carried audio earlier in this call and is now delivering nothing but bit-for-bit zero samples. A live capture of a quiet room always has a noise floor, so this is a stopped source, not a pause. | The live tap first warns, then reconnects by itself, up to 3 attempts per dropout, and reports `recovered` or `gave up` (below). What this side says during the dropout is gone. The transcript gets a marker at that moment: `[Audio missing from here: ...]` (Dutch UI: the same sentence in Dutch). |

**Fix:** follow the row you land in. There is no threshold to tune first: `signal_chunks=` on
the same line counts the frames that cleared the digital-silence floor, and one such frame is
enough to prove the whole chain works.
**Why this happens:** most often the audio is simply not on this machine. On 2026-09-05 an hour
went into debugging a tap that was never broken, because nothing in the running system could
say which of the two states it was in.

Knobs, if you need them: `AUDIO_TAP_HEARTBEAT_SECONDS` (cadence),
`AUDIO_TAP_SIGNAL_FLOOR_RMS` (digital-silence floor, not a speech threshold),
`AUDIO_TAP_NO_FRAMES_WARN_SECONDS`, `AUDIO_TAP_SILENT_WARN_SECONDS` and
`AUDIO_TAP_SIGNAL_LOST_WARN_SECONDS` and, for the notetaker, `AUDIO_TAP_NO_SYSTEM_AUDIO_WARN_SECONDS` (when a warning appears). The silent-tap
warning fires only while the tap has never once carried audio this call, so an ordinary
pause in a conversation can never trigger it. The signal-lost warning is the mirror image:
it needs the tap to have carried audio first, and it counts only bit-for-bit zero frames,
so a pause resets it on its first non-zero sample.

AudioTee's own stderr is logged line by line at INFO, including `audiotee: device_change ...` lines, so a device or route change that
happens mid-call leaves a trace next to the heartbeat:

```
tail -n 400 data/logs/recorder.log | grep "AudioTee:"
```

## Problem: Transcription labels the other side's audio as "You"

See also FAQ: [YouTube audio gets tagged as "JIJ" while I'm not talking](FAQ.md#faq-youtube-audio-wordt-getagged-als-jij-terwijl-ik-niet-praat)

**Symptom:** system audio is labeled as your own speaker.
**Diagnosis:** `tail -n 200 data/logs/recorder.log | grep -iE "single-stream|fallback|speaker"`
**Fix:**
1. Make sure dual-stream capture is active
2. Avoid the single-stream fallback (check the audio device setup)
3. Check that the audio permission is granted (see the heartbeat section above)
**Why this happens:** in single-stream mode speaker separation is limited; labeling can shift.

<a id="problem-timer-in-dashboard-loopt-niet-terwijl-ik-wl-audio-hoor"></a>
## Problem: Timer in the dashboard doesn't run even though I do hear audio

See also FAQ: [Talk-time timer gets stuck while audio is running](FAQ.md#faq-talk-time-timer-blijft-hangen-terwijl-audio-wel-loopt)

**Symptom:** you hear audio/transcription but the talk-time timer stays still or updates too slowly.
**Diagnosis:** `tail -f data/logs/recorder.log | grep "talk_time_snapshot"`
**Fix:**
1. Check `.env` for `TALK_TIME_HEARTBEAT_MS=1000` (or another desired value).
2. Quit OnCue and open it again.
3. Start the call again and verify that `talk_time_snapshot` keeps arriving every second.
**Why this happens:** in single-stream BlackHole mode VAD events are sometimes sparse; heartbeat events keep the timer and ratio updates running between speech events.

## Problem: The call runs but no pain points ever appear

**Symptom:** transcription works, talk-time moves, and the pain-point panel
stays empty for the whole call. Nothing in the log looks wrong.

**First check whether the detector is even running.** This is the common cause,
and it is not a detection-quality problem:

```bash
bash scripts/oncue_chain.sh check          # item 6 reports detection for the next call
grep -E "Enabled modules|Disabled modules|Detector is disabled" data/logs/recorder.log | tail -5
```

`Enabled modules` lists what the call actually started. If `detector` is
missing from it, no detection was ever attempted. `Disabled modules` names it
explicitly with the source of the value, and a disabled detector also logs a
warning. In the dashboard, a call running without detection carries a standing
indicator on the setup screen and in the call view.

**Fix:** pick a preset that enables detection (`full_demo` or `pitch`; both also switch on in-call slides, a Pro feature), or tick
the AI-detection toggle before pressing Start. `discovery`, `coaching_only` and `notetaker`
switch it off by design. Detection of pain points, objections and buying signals runs locally and needs no LLM key; suggestions, summary and phase need an AI service (the default "None" produces none).

**If the detector IS running and still produces nothing**, the heartbeat says
why:

```bash
grep -E "Detector heartbeat|Detector session summary|first transcript chunk" data/logs/recorder.log | tail -5
```

- No `first transcript chunk` line at all: the detector is up but receiving
  nothing. The problem is upstream, in the transcript channel — see "No
  transcription appearing after 30s".
- A heartbeat with a high `skipped_not_prospect`: chunks are arriving but are
  labelled as your own speech, so classification never runs on them. Check the
  speaker mapping, especially on a single-stream capture route.
- A heartbeat with `classified` climbing but `dropped_low_confidence` taking
  everything: detection is running and nothing clears the threshold. That is a
  tuning question, not a fault.

**Why this happens:** on 2026-09-05 four live sessions produced nine
transcripts and zero detections because the dashboard was silently sending
`pain_points: false`. At the time nothing in the log or the UI said so, and a
detector dropping every chunk looked exactly like a detector that had never
started. Both halves of that are now visible, which is what the checks above
read.

## Problem: Module crashes silently

See also FAQ: [The log is empty / contains errors — and which log is it?](FAQ.md#faq-data-logs-runtime-log-is-leeg-bevat-errors)

**Symptom:** the UI seems silent, but there's no clear error in the browser.
**Diagnosis:** `tail -n 200 data/logs/recorder.log`
**Fix:**
1. Look at the stacktrace in the runtime log
2. Quit OnCue (or run `scripts/launcher/stop-oncue.command`)
3. Open OnCue again
4. If needed: run foreground `python -m oncue`
**Why this happens:** a background run sends errors to the log file; without checking the log file it seems "silent".

## Problem: Corporate Mac blocks installation

See also FAQ: [My work Mac refuses the installation (corporate MDM)](FAQ.md#faq-mijn-werk-mac-weigert-de-installatie-corporate-mdm)

**Symptom:** brew/cask install fails or permissions can't be changed.
**Diagnosis:**
- `brew doctor`
- `profiles status -type enrollment`
- error message text in the installer output
**Fix:**
1. Ask IT for temporary or permanent permission for:
   - Homebrew packages/casks
   - Audio driver install (BlackHole, only for the manual fallback)
   - Microphone and Audio Recording permissions for `OnCue` (the one-line install's launcher may be listed as `applet`) or Terminal/iTerm
2. Have IT run the installer together with you
**Why this happens:** MDM/security policies block local developer-like behavior on managed devices.

## Problem: Antivirus blocks the install script with IDP.Generic (Windows)

**Symptom:** the scanner blocks or quarantines `scripts/install.ps1` with `IDP.Generic`, as seen with Norton's behaviour protection (high risk). Avast and AVG use the same detection engine and detection name.

**Fix:** follow [Antivirus alert: IDP.Generic in INSTALL.md](../INSTALL.md#antivirus-alert-idpgeneric) to check the script's source and any published checksum, then restore and allow the genuine file and run the installer again. This is a heuristic alert on the unsigned script, not a known threat. OnCue reports these false positives to the vendors.

## Problem: Phone Link call audio is missing or the phone no longer connects (Windows)

For Phone Link calls, use a wired headset or the laptop's own speakers and microphone. Bluetooth headsets connected to the PC do not receive Phone Link call audio, as documented by [Microsoft's Phone Link call troubleshooting](https://support.microsoft.com/en-us/windows/apps/phonelink/troubleshooting-calls-in-the-phone-link).

If Phone Link no longer reaches the phone, remove the pairing and pair again: open Phone Link on the PC and scan its pairing QR code with the phone, then follow the prompts on both devices. See [Microsoft's Phone Link setup and unpairing instructions](https://support.microsoft.com/en-us/windows/apps/phonelink/phone-link-requirements-and-setup).

<a id="problem-wasapi-loopback-capture-geeft-geen-audio-windows"></a>
## Problem: WASAPI loopback capture produces no audio (Windows)

See also FAQ: [Does this work on Windows / Linux / iPad?](FAQ.md#faq-werkt-dit-op-windows-linux-ipad)

Windows is supported and uses WASAPI loopback (`soundcard`) instead of AudioTee/BlackHole. The stream never fails hard: any setup error lets the prospect stream keep running silently with an `audio_warning` on the dashboard instead of crashing the call.

**Symptom:** the prospect stream stays silent (no transcript from the other side), the dashboard shows an `audio_warning`.
**Diagnosis:** `tail -n 120 data/logs/recorder.log` (or the `audio_warning` panel on the dashboard) and match the exact text:
- `"Python package 'soundcard' is missing ..."` → package not installed.
- `"No default audio output device found ..."` → Windows has no default playback device.
- `"Could not open a WASAPI loopback device for the default output device."` → the default device doesn't support loopback recording.
- `"... did not respond when opening ..."` → the loopback device hung while opening.

The warnings follow `LANGUAGE`: English by default, Dutch with `LANGUAGE=nl`.

Reproducible on its own without starting a call:
```bash
.venv\Scripts\python -c "import soundcard as sc; s=sc.default_speaker(); print(s); print(sc.get_microphone(s.id, include_loopback=True))"
```

**Fix:**
1. Package missing: run `scripts\install.ps1` again (or `pip install ".[windows]"` in a checkout).
2. No default device: set a default playback device via Windows Settings > System > Sound, and start the call again.
3. Device switched/disconnected during a call (e.g. Bluetooth headphones connected or disconnected): OnCue checks the default output endpoint every 2 seconds and re-attaches on its own, logging `WASAPI loopback default output endpoint changed, re-attaching: <old> -> <new>`. With `WINDOWS_ENDPOINT_FOLLOW=true` (opt-in, not yet tested on Windows hardware) it instead follows the endpoint where a call app plays. If it stays quiet, stop and start the call again — that reopens the WASAPI stream against the (new) default device.
4. Check that `AUDIO_CAPTURE_METHOD` is set to `wasapi`, or is empty (that's the Windows default — see `.env.example`).
5. Want the tap on a specific device regardless of what Windows currently calls the default (e.g. always the headset, even while a monitor's DisplayPort audio is the system default)? Set `AUDIO_WASAPI_ENDPOINT_NAME` in `.env` to a substring of the device name (e.g. `Realtek` or `Headset`). An unmatched name logs one warning and falls back to the default device instead of failing the call; a matched name is pinned and is never displaced by a later default-device change, so point 3's auto re-attach only applies when this is left empty.
**Why this happens:** `WasapiLoopbackStream` is "degrade-not-raise": any setup error logs a warning and leaves the stream silent instead of crashing the background task. So the cause is literally in the warning text.

## Problem: I hear myself back / echo during the call (Windows, WASAPI)

See also FAQ: [Does this work on Windows / Linux / iPad?](FAQ.md#faq-werkt-dit-op-windows-linux-ipad)

**Symptom:** you hear your own voice back with a delay, or the transcription contains duplicate/repeated sentences.
**Diagnosis:** are you playing the call through speakers instead of a headset/headphones?
**Fix:**
1. Use a headset or headphones, not speakers.
2. WASAPI loopback taps the entire system output channel (whole-endpoint) — unlike AudioTee on macOS, it can't isolate a single app. With speakers your microphone picks that output channel back up (self-capture/echo).
**Why this happens:** inherent to whole-endpoint loopback, not a bug. Windows support is experimental. See the [Windows section in INSTALL.md](../INSTALL.md#windows).

<a id="problem-no-transcript-after-stop"></a>
## Problem: No `transcript.md` after Stop

**Symptom:** after Stop the recording shows "Transcription failed" or no transcript appears.
**Diagnosis:** the session folder `data/sessions/<time>/` holds `transcription-failed.txt` with the reason; details are in `recorder.log`.
**Fix:**
1. "Waiting for the speech model" is not a failure: the model is still downloading or the download failed. The recording is transcribed once the model is there; retry a failed download on the start page or restart OnCue. With `WHISPER_CPP_MODEL_PATH` or a non-default `WHISPER_MODEL`, the wait ends only when that file exists; the download fetches the default model
2. With `WHISPER_BACKEND=whisper.cpp` (default) check that `whisper-cli` exists (see the install status block)
3. Check free disk space and the reason in `transcription-failed.txt`

<a id="problem-recording-stopped-by-itself"></a>
## Problem: My recording stopped by itself

**Cause:** auto-stop. The notetaker stops when both tracks stay quiet for 120 seconds (the clock starts at the first sound and stands still while paused; a recording that is silent from the start never stops by itself, so stop it with **Stop**); what was recorded is kept and transcribed.
**Fix:** set `RECORDER_AUTOSTOP_SILENCE_SECONDS` (at least 90, `0` is off) or the levels `RECORDER_AUTOSTOP_PROSPECT_DB` and `RECORDER_AUTOSTOP_SELF_DB`. Live coach instead asks after 10 minutes of silence whether to keep recording and stops after 2 minutes without an answer.

<a id="problem-system-audio-lost-or-missing"></a>
## Problem: "System audio lost", "gave up" or "No system audio has been heard yet"

- **Lost / reconnecting:** the system track delivered exact zeros for 30 seconds after carrying audio. OnCue reconnects by itself (3 attempts, marked in the transcript) and says when it recovered. What was said in between is not in the transcript.
- **Gave up (`tap_gave_up`):** still zeros after 3 attempts. Check the sound output (a sleeping headset, another output), then stop and start the recording.
- **`no_system_audio`:** notetaker only: the system track has been exact zero since the start for 120 seconds while the microphone carried signal. The call probably does not play through this Mac. It is a warning only; the first real system signal clears it.

## Problem: The recording bar shows "connection lost" or is missing

"Connection lost" means the bar cannot reach the server: check that the library opens on `http://127.0.0.1:8760/`. "The recording bar is missing. OnCue continues without it." is a notification only; `BAR_HOTKEY` (default `ctrl+option+r`) starts and stops a recording from anywhere.

## Problem: The other side's words also appear as my lines (macOS, speakers)

Use a headset, or keep `TRANSCRIPT_ECHO_FILTER=true` (the default): it drops microphone lines that are loudspeaker echo of the other track, in the transcript and report.

## Extra: quick health scan

Start here, before anything else in this document:

```bash
bash scripts/oncue_chain.sh check
```

Read-only: it starts nothing, stops nothing, and changes nothing. It prints one
line per check with OK, WARN or FAIL, and every line that is not OK comes with
the command that fixes it. It covers the venv, whether that venv carries every
command `pyproject.toml` declares (a checkout updated without a reinstall keeps
the old set, silently), whether the hub is up and answering, which checkout owns
the hub port (there is usually more than one clone on a machine and they look
identical from the outside), the MCP
registration, whether exactly one meeting app is running (which gates automatic
call start, not the tap), whether detection
will be on for the next call, and whether the log files are present and
writable.

`bash scripts/oncue_chain.sh up` does the same and then starts what is missing,
including launching the backend in a real Terminal window, which is the launch
route the audio tap needs.

The older manual triage set still works if you want to run the steps yourself:

```bash
python scripts/verify_audio.py
lsof -nP -iTCP:8760 -sTCP:LISTEN
```

If this isn't enough, share the output + `data/logs/recorder.log` in GitHub Discussions or with the support channel.
