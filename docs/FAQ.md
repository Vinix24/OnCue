# FAQ — Solve problems yourself (macOS)

This document is self-serve. For each problem you get a concrete path to recovery without a support ticket.

Order of operations:
1. This FAQ
2. [TROUBLESHOOTING.md](TROUBLESHOOTING.md)
3. [SETUP_EXPECTATIONS.md](SETUP_EXPECTATIONS.md)
4. GitHub Discussions
5. Email: `info@vincentvandeth.nl`

Commands below assume the one-line install in `~/OnCue`: run them from there (`cd ~/OnCue`) and use `.venv/bin/python`, because the install puts no `python` on your PATH. The .dmg app keeps its data and logs under `~/Library/Application Support/OnCue/data/` instead. After a problem, run the one-line install again (it is safe to repeat); `scripts/first-run.sh` is a legacy path.

## Category 1 — Installation & first start

<a id="faq-het-installatiescript-faalt-op-blackhole-unidentified-developer"></a>
### Q: The installation script fails on BlackHole ("unidentified developer")

Neither the one-line install nor the release route installs BlackHole; only the legacy `scripts/first-run.sh` does. BlackHole matters only if you choose the manual fallback instead of the default AudioTee tap. Diagnosis and fix: [TROUBLESHOOTING.md — BlackHole does not appear in Audio MIDI Setup](TROUBLESHOOTING.md#problem-blackhole-verschijnt-niet-in-audio-midi-setup).

<a id="faq-homebrew-commando-vraagt-om-password-is-dat-veilig"></a>
### Q: Homebrew command asks for a password (is that safe?)

**What you see:** Terminal asks for your Mac password during the install.
**Why this happens:** Homebrew's installer needs administrator rights once; the release route does not use Homebrew.
**Fix it yourself:**
1. Only the build route (the fallback of the one-line install) asks for your Mac password, once, for Homebrew. The release route asks for none. The password is the one you log in with, and you do not see it while typing.
2. The installer is Apple's and Homebrew's own: the Terminal shows which one asks. Do not type your password anywhere else, and never give it to an AI assistant.
3. Run the one-line install again after an error: it is safe to repeat. See [INSTALL.md](../INSTALL.md#one-line-in-terminal-the-second-route).
**When this does NOT work:** Look at [docs/TROUBLESHOOTING.md](TROUBLESHOOTING.md). If it's a managed work Mac: email `info@vincentvandeth.nl`.

<a id="faq-python-3-11-not-found-tijdens-setup"></a>
### Q: "Python 3.11 not found" during setup

On the release route this cannot happen: Python 3.11 comes from a private copy of uv inside `~/OnCue/.tools` and your system Python is not used. On the build route `install.sh` accepts only Python 3.11 and tells you to run the one-line install again when the environment is missing. Run the one-line line again (it is safe to repeat, see [INSTALL.md](../INSTALL.md#one-line-in-terminal-the-second-route)); the full log is in `~/Library/Logs/OnCue/install-<timestamp>.log`.

<a id="faq-script-hangt-bij-downloading-whisper-model"></a>
### Q: Script hangs at "Downloading Whisper model"

Step-by-step diagnosis and fix: [TROUBLESHOOTING.md — Whisper model download stalls or fails](TROUBLESHOOTING.md#problem-whisper-model-download-stalls-or-fails).

<a id="faq-na-installatie-kan-ik-geen-geluid-meer-horen-van-mijn-mac"></a>
### Q: After installation I can no longer hear sound from my Mac

The default AudioTee tap (`tap_all`) changes no output device, so this only happens on the manual BlackHole fallback, where your Mac plays through a Multi-Output device. Set the output in System Settings, Sound back to your speakers or headset. OnCue needs no virtual device for its default tap.

<a id="faq-mijn-werk-mac-weigert-de-installatie-corporate-mdm"></a>
### Q: My work Mac refuses the installation (corporate MDM)

Step-by-step diagnosis and fix: [TROUBLESHOOTING.md — Corporate Mac blocks installation](TROUBLESHOOTING.md#problem-corporate-mac-blocks-installation).

## Category 2 — Audio problems

By default, OnCue taps the entire system output mix via AudioTee: a Core Audio process-tap over the full output (`tap_all`). You don't have to select a meeting app and no audio routing is needed — it doesn't matter which or how many apps are open. BlackHole/Multi-Output ("OnCue Output") is a manual fallback you can choose yourself; it does not kick in automatically. The steps below that refer to "OnCue Output" are about that manual fallback.

<a id="faq-bluetooth-headset-en-telefoongesprek-geen-transcript"></a>
### Q: Bluetooth headset + iPhone relay call produces no prospect transcript

**What you see:** You call via iPhone Continuity or FaceTime audio, OnCue is running, but the caller's transcript stays empty.
**Why this happens:** Caller audio flows through `avconferenced` (the macOS telephony daemon) and never reaches the system output, so neither the default tap nor BlackHole hears it.
**Fix it yourself:** The phone-call tap `PROSPECT_SOURCE=audiotee_call` is a Pro feature (`audio.calltap`). With Pro, OnCue selects it by itself when it sees a phone or FaceTime call (autostart is Pro too); you can also set it in `.env` and restart. Check:
```bash
grep -iE 'calltap|audiotee_call|avconferenced' ~/OnCue/data/logs/copilot.log | tail -20
```
**When this does NOT work:** Is the call really running through the Mac (not a Wi-Fi call that stays on the phone)? A Bluetooth headset is no obstacle in this mode.

<a id="faq-mijn-microfoon-wordt-niet-gedetecteerd-door-oncue"></a>
### Q: My microphone is not detected by OnCue

Step-by-step diagnosis and fix: [TROUBLESHOOTING.md — Microphone permission denied for Terminal/Python](TROUBLESHOOTING.md#problem-microphone-permission-denied-voor-terminalpython).

<a id="faq-ik-hoor-mijn-eigen-stem-dubbel-echo-tijdens-de-call"></a>
### Q: I hear my own voice doubled / echo during the call

OnCue only listens; it plays nothing back. A doubled voice is speakers feeding back into your microphone or the call app itself: wear a headset. In the transcript, microphone lines that are loudspeaker echo of the other side are dropped while `TRANSCRIPT_ECHO_FILTER=true` (the default; `false` keeps every line); the system track is kept. If your own lines still repeat the other side, see [TROUBLESHOOTING.md — the other side's words also appear as my lines](TROUBLESHOOTING.md#problem-the-other-sides-words-also-appear-as-my-lines-macos-speakers).

<a id="faq-ik-hoor-de-prospect-niet-door-mijn-koptelefoon"></a>
### Q: I can't hear the prospect through my headphones

With the default AudioTee tap OnCue changes no output device, so you hear the call as before: check System Settings, Sound, Output and the speaker setting in the call app. Only on the manual BlackHole fallback is the output set to "OnCue Output"; your headphones must be part of that Multi-Output Device ([which one to choose](#faq-welk-multi-output-device-moet-ik-kiezen-in-audio-midi-setup)). YouTube and Spotify follow the same rule: the default tap takes the whole output mix, the fallback only hears what plays through "OnCue Output". No sound at all after the install: [After installation I can no longer hear sound](#faq-na-installatie-kan-ik-geen-geluid-meer-horen-van-mijn-mac).

<a id="faq-mijn-externe-usb-microfoon-werkt-niet-airpods-jabra-shure-mv7-etc"></a>
### Q: My external USB microphone doesn't work (AirPods, Jabra, Shure MV7, etc.)

Pick the device in System Settings, Sound, Input before the call; OnCue records that input and falls back to the default input when it is missing. Check the device with `.venv/bin/python scripts/verify_audio.py` and the permission with [TROUBLESHOOTING.md — Microphone permission denied](TROUBLESHOOTING.md#problem-microphone-permission-denied-voor-terminalpython). Bluetooth earbuds that stop mid-call: [Bluetooth headphones work at first, then stop working](#faq-bluetooth-koptelefoon-werkt-eerst-wel-dan-niet-meer).

<a id="faq-bluetooth-koptelefoon-werkt-eerst-wel-dan-niet-meer"></a>
### Q: Bluetooth headphones work at first, then stop working

**What you see:** Mid-call your Bluetooth headset switches profile, is switched off or disconnects, and your microphone goes quiet.
**Why this happens:** When a call app takes the headset microphone, Bluetooth earbuds switch from the music profile to the headset profile and the input device pauses or disappears for a few seconds. A headset that is switched off or a USB device that is pulled disappears completely. Without a fix, the recording would have a hole in it and everything after it would land too early.
**What OnCue does about it:**
1. The microphone track follows the clock. A pause of more than about 1 second is filled with silence.
2. When the input device disappears, OnCue notices after about 2 seconds without audio, keeps filling silence in real time and reopens the microphone you configured (by name). If that device is not there, it opens the default input.
3. On Windows, if the microphone ran on the fallback and the original device is present again, OnCue switches back to it. On macOS it stays on the fallback microphone for the rest of the recording.
4. On Windows, if the output device vanishes, the system sound track keeps running with silence. OnCue retries every second on the current default output (or on the pinned endpoint once it is back) and warns once per outage.
5. When you stop a recording, every track that received audio is padded with silence to the call length, so both WAV files end equally long. The padding is recorded per track as `end_padding_ms` in `metadata.json`.
6. The log shows it: `Mic device lost`, `Mic device reopened` (with `(fallback)` when another microphone took over), `Mic switched back to original device`, and on Windows `WASAPI loopback re-attached`.

**Fix it yourself:**
1. On macOS, set the input you want in System Settings, Sound, Input before the call. After an outage OnCue reopens the configured microphone or the default input, not a device you pick later.
2. If the device never comes back, OnCue continues on the default device. Pick the device you want as the default and start a new recording.
3. If the system sound does not return after a Windows outage, set the replacement output as the Windows default, or pin it with `AUDIO_WASAPI_ENDPOINT_NAME` (see [INSTALL.md](../INSTALL.md)).
4. Verify the audio setup with:
```bash
.venv/bin/python scripts/verify_audio.py
```
**When this does NOT work:** If no input device exists at all, OnCue keeps retrying every second and the microphone track stays silent in the meantime. If routing keeps going wrong: follow the audio section in [docs/TROUBLESHOOTING.md](TROUBLESHOOTING.md).

<a id="faq-welk-multi-output-device-moet-ik-kiezen-in-audio-midi-setup"></a>
### Q: Which multi-output device should I choose in Audio MIDI Setup?

Step-by-step diagnosis and fix: [TROUBLESHOOTING.md — Multi-Output Device creation fails (Core Audio error)](TROUBLESHOOTING.md#problem-multi-output-device-creation-fails-core-audio-error).

<a id="faq-wat-als-ik-headset-met-microfoon-en-speakers-in-een-device-heb"></a>
### Q: What if I have a headset with microphone and speakers in one device?

It works like any other microphone: choose the headset as input in System Settings, Sound, Input. The default tap needs no output routing, and a headset keeps your speakers from echoing into the microphone.

<a id="faq-hoe-test-ik-of-audio-correct-gerouteerd-is-voor-een-echte-call"></a>
### Q: How do I test whether audio is routed correctly BEFORE a real call?

Run `.venv/bin/python scripts/verify_audio.py` from `~/OnCue` and fix the first FAIL. Then record a 30-second test with a video playing in the call app (and your own voice): both sides must appear in `transcript.md`. A missing other side: [TROUBLESHOOTING.md — No audio at all](TROUBLESHOOTING.md#problem-no-audio-at-all-and-i-cant-tell-whether-the-tap-is-broken-or-the-room-is-quiet).

### Q: Does OnCue start recording by itself when a call begins?

**What you see:** You want the notetaker to write down every call without pressing Record, but you also never want it to record silently.
**Why this happens:** OnCue can watch which app uses the microphone, but consent stays per call.
**Fix it yourself:**
1. Set `NOTETAKER_AUTOSTART=true` in `.env` (or switch it on in Settings) on macOS 14.2+. It is off by default in this release.
2. When a listed call app uses the microphone for about two seconds, the bar asks "<App> is using your microphone. Record?". This covers incoming and outgoing calls on the Mac (phone and FaceTime) and calls in Teams, Zoom, Webex, Slack and Google Meet, plus browser calls (Teams, Meet, Proton Meet, Zoom) in Safari, Chrome, Firefox, Edge, Arc and Brave. Record starts a normal recording; No asks again only after that app releases the microphone.
3. The question and the notes layer are free. Adding the sales assistant through the question needs a Pro licence (`system.autostart`) and an installed Live coach (without it the question offers notes only); starting the assistant by hand stays free.
4. The recording that the question started stops by itself when all recognised call apps have released the microphone. A recording you started by hand is not stopped this way.
5. A macOS notification with Record and No is optional: turn on "Show the autostart question as a notification" in Settings (off by default).
6. An app that is only open does not trigger. A call answered on your iPhone does not reach the Mac as microphone use, so it does not trigger either.
**When this does NOT work:** Check that the setting is `true`, that you are on macOS 14.2+, that the app is listed, and that `CONSENT_TRACKING_ENABLED=true`. On Windows the setting is ignored (one log line).

## Category 3 — Dashboard & UI

<a id="faq-dashboard-opent-niet-via-file-dubbel-klik"></a>
### Q: Dashboard doesn't open when I double-click the HTML file (file://)

**What you see:** You open `dashboard/index.html` directly via Finder or the browser's open-file, and the dashboard shows a CORS error or doesn't work.
**Why this happens:** The backend only allows CORS for `http://localhost:8760`. Access via `file://` is deliberately blocked (security fix F02) — otherwise any local HTML page could drive the hub.
**Solution:**
1. Make sure the backend is running (`bash scripts/start.sh`).
2. Open the dashboard via: `http://localhost:8760/dashboard`
3. Save this address as a browser bookmark.
**When this does NOT work:** If the backend is running but `http://localhost:8760/dashboard` gives a 404, check `WS_HUB_PORT` in `.env`.

<a id="faq-dashboard-toont-verbonden-met-backend-maar-er-gebeurt-niks"></a>
### Q: Dashboard shows "Connected to backend" but nothing happens

"Connected" only says the page reached the server; nothing moves until a call is started from setup and audio arrives. Start the call from setup (not a reload mid-call), then look at the log: `grep -iE 'start_call|transcrib|talk|pain' ~/OnCue/data/logs/copilot.log | tail -n 20` (.dmg app: `~/Library/Application Support/OnCue/data/logs/`). No transcript: [No transcription appearing after 30s](TROUBLESHOOTING.md#problem-no-transcription-appearing-after-30s). No pain points: [The call runs but no pain points ever appear](TROUBLESHOOTING.md#problem-the-call-runs-but-no-pain-points-ever-appear).

<a id="faq-start-call-knop-geeft-een-foutmelding"></a>
### Q: "Start Call" button gives an error

Step-by-step diagnosis and fix: [TROUBLESHOOTING.md — Dashboard "Start Call failed"](TROUBLESHOOTING.md#problem-dashboard-start-call-mislukt).

<a id="faq-talk-time-balk-beweegt-niet-tijdens-de-call"></a>
### Q: Talk-time bar doesn't move during the call

The bar follows voice activity per stream: your microphone is you, the system sound is the other side. A bar that stays still means one stream carries no voice: check the system tap with [TROUBLESHOOTING.md — No audio at all](TROUBLESHOOTING.md#problem-no-audio-at-all-and-i-cant-tell-whether-the-tap-is-broken-or-the-room-is-quiet), and the timer with [Timer stays at 00:00](#faq-timer-blijft-op-00-00-staan).

<a id="faq-timer-blijft-op-00-00-staan"></a>
### Q: Timer stays at 00:00

**What you see:** Talk-time percentages sometimes do move, but the timer stays at **00:00**.
**Why this happens:** The timer starts with `start_call`; if that message did not arrive or the page was reloaded mid-call, the timer and the talk-time state fall out of sync.
**Fix it yourself:**
1. Do a clean restart with `bash scripts/stop.sh && bash scripts/start.sh`.
2. Then start the call again from setup (not via browser back/forward).
3. Verify it works with:
```bash
tail -n 150 data/logs/copilot.log | grep -iE 'start_call|call_start|talk-time'
```
**When this does NOT work:** Does this keep happening on main? Add a log + timestamp in GitHub Discussions or email `info@vincentvandeth.nl`.

<a id="faq-talk-time-timer-blijft-hangen-terwijl-audio-wel-loopt"></a>
### Q: Talk-time timer hangs while audio is running

Step-by-step diagnosis and fix: [TROUBLESHOOTING.md — Timer in the dashboard doesn't run while I do hear audio](TROUBLESHOOTING.md#problem-timer-in-dashboard-loopt-niet-terwijl-ik-wl-audio-hoor).

<a id="faq-transcriptie-verschijnt-niet-of-pas-na-30-seconden"></a>
### Q: Transcription doesn't appear (or only after 30 seconds)

Step-by-step diagnosis and fix: [TROUBLESHOOTING.md — No transcription appearing after 30s](TROUBLESHOOTING.md#problem-no-transcription-appearing-after-30s).

<a id="faq-dashboard-verliest-verbinding-na-mac-uit-slaap-komt"></a>
### Q: Dashboard loses connection after Mac wakes from sleep

The dashboard reconnects its sockets by itself, waiting 1 second and doubling up to 30 seconds, and the header shows "reconnecting" meanwhile. Audio is not captured while the Mac sleeps, so keep it awake during a call. A reload mid-call can desync the timer: [Timer stays at 00:00](#faq-timer-blijft-op-00-00-staan).

<a id="faq-pijnpunten-paneel-is-leeg-ondanks-dat-prospect-ze-noemt"></a>
### Q: Pain points panel is empty even though the prospect mentions them

The usual cause is that the detector is not running: the presets `discovery`, `coaching_only` and `notetaker`, or an unticked AI-detection toggle, switch it off; detection needs no LLM key. Pain points also follow the call language (`CALL_LANGUAGE`, see [own pain points](#faq-hoe-voeg-ik-eigen-pijnpunten-toe-bovenop-de-standaard-12)). Checks: [TROUBLESHOOTING.md — no pain points ever appear](TROUBLESHOOTING.md#problem-the-call-runs-but-no-pain-points-ever-appear).

<a id="faq-slide-verschijnt-niet-ondanks-gedetecteerd-pijnpunt"></a>
### Q: The presentation panel does not update during the call

Showing slides while a call runs is a Pro feature (`presentation.dynamic_slides`). Without Pro the panel stays as it is. With Pro, check that `DYNAMIC_SLIDES=true` and that a pain point was detected first.

<a id="faq-end-call-gaat-terug-naar-setup-in-plaats-van-rapport-tonen"></a>
### Q: End Call returns to setup instead of showing the report

**What you see:** After End Call you return to setup instead of directly to the report view.
**Why this happens:** Historical UI-flow mismatch; the report is often written but not opened automatically.
**Fix it yourself:**
1. Do a clean restart with `bash scripts/stop.sh && bash scripts/start.sh`.
2. Then start the call again from setup (not via browser back/forward).
3. Verify it works with:
```bash
ls -lt data/reports | head -n 5
```
**When this does NOT work:** Does this keep happening on main? Add a log + timestamp in GitHub Discussions or email `info@vincentvandeth.nl`.

## Category 4 — Speaker recognition

<a id="faq-youtube-audio-wordt-getagged-als-jij-terwijl-ik-niet-praat"></a>
### Q: YouTube audio is tagged as "You" while I'm not talking

Step-by-step diagnosis and fix: [TROUBLESHOOTING.md — Transcription labels YouTube audio as "JIJ"](TROUBLESHOOTING.md#problem-transcription-labels-youtube-audio-as-jij).

<a id="faq-prospect-en-ik-worden-omgedraaid-in-talk-time"></a>
### Q: Prospect and I are swapped in talk-time

Your microphone stream is you and the system sound is the other side, so a swap means the wrong input is selected in System Settings, Sound, Input, or the single-stream fallback maps all speech to one side (`SINGLE_STREAM_SPEAKER_DEFAULT`, `prospect` or `self`). Check which is active: `grep -iE 'single-stream|fallback|speaker' ~/OnCue/data/logs/recorder.log`. See [TROUBLESHOOTING.md — labels the other side's audio as "You"](TROUBLESHOOTING.md#problem-transcription-labels-the-other-sides-audio-as-you).

<a id="faq-per-person-labels-after-the-call"></a>
### Q: How do I get a label per person after the call?

Live and in `transcript.md` there are two labels: your microphone and the system sound, so everyone on the call is one "other side" (also two speakers in one video). Per-person labels (`SPEAKER_00`, ... anonymous, no voice profile is stored) exist only afterwards: from `~/OnCue` run `.venv/bin/python scripts/post_process_call.py data/sessions/<time>/system.wav -o labeled.txt` (needs the WAV: `NOTETAKER_KEEP_AUDIO=true`, the default). `--backend auto` uses sherpa-onnx without a token for 2 speakers or fewer (`--num-speakers 2`), and pyannote for 3 or more, which needs a Hugging Face token (`HUGGINGFACE_TOKEN` or `--hf-token`); without a token a group goes to sherpa with a warning and voices may share a label. Accents have no setting of their own. Details: [DIARIZATION.md](DIARIZATION.md).

## Category 5 — Whisper & transcription

<a id="faq-mlx-whisper-levert-geen-transcripten-tijdens-call"></a>
### Q: mlx-whisper backend is running but no transcripts appear (call active, audio OK)

mlx-whisper is an experimental fallback ([KNOWN_ISSUES.md](../KNOWN_ISSUES.md)). If the call runs and audio shows signal but no transcript appears, set `WHISPER_BACKEND=whisper.cpp` in `.env` and restart. If whisper.cpp stays empty too, the cause is the audio (see Category 2), not the backend.

<a id="faq-whisper-warmup-duurt-te-lang-30-seconden"></a>
### Q: Whisper warmup takes too long (30 seconds+)

The first transcription after Start loads the model, which takes a while on a slow Mac. `WHISPER_EAGER_WARMUP=true` in `.env` loads it when the backend starts instead (about 5-15 seconds slower startup, but the first call begins at once). A first start also downloads the model: [Script hangs at "Downloading Whisper model"](#faq-script-hangt-bij-downloading-whisper-model).

<a id="faq-transcriptie-mist-de-eerste-zin-van-de-call"></a>
### Q: Transcription misses the first sentence of the call

**What you see:** The very first sentence is missing, after that transcription runs fine.
**Why this happens:** Cold-start/warmup was still in progress when the call already started.
**Fix it yourself:**
1. Warm up the pipeline before your real call (short test sentence + system audio).
2. Check the model choice and temporarily switch to `large-v3-turbo` as a baseline.
3. Verify it works with:
```bash
tail -n 120 data/logs/copilot.log | grep -iE 'warmup|first|transcrib'
```
**When this does NOT work:** If transcription stays structurally poor: follow [docs/FINETUNING_GUIDE.md](FINETUNING_GUIDE.md).

<a id="faq-transcriptie-bevat-hallucinaties-uitgevonden-zinnen-tijdens-stilte"></a>
### Q: Transcription contains "hallucinations" (invented sentences during silence)

Whisper can invent text on silence (subtitle credits, "thanks for watching"). The live path drops those known phrases and lines without any letter, and Silero VAD keeps silence away from the model. If an invented line still gets through, lower the background noise or the microphone gain and report the line with a log extract in GitHub Discussions.

<a id="faq-custom-vocabulary-for-product-names"></a>
### Q: How do I teach OnCue my product names (custom vocabulary)?

Copy `config/transcription_vocabulary.yaml` (Dutch; `_en` for English), put the terms Whisper gets wrong under `terms` and point `WHISPER_VOCABULARY_CONFIG` at the copy (`WHISPER_VOCABULARY_ENABLED=true` is the default; the parakeet backend ignores it). The prompt has a hard budget of 223 tokens for the framing sentence plus all terms: a Dutch proper noun costs about 4, so roughly 55 terms. Over budget, whisper.cpp silently drops the start of the prompt, so check the file from `~/OnCue`: `.venv/bin/python scripts/render_vocabulary.py <file>.yaml` prints the prompt and `tokens: n / 223`, and exits 1 when it is over ([CONFIG.md](CONFIG.md#a-vocabulary-file-per-customer)).

<a id="faq-welk-whisper-model-moet-ik-kiezen-base-medium-large-v3-turbo"></a>
### Q: Which Whisper model should I choose: base / medium / large-v3 / turbo?

Leave `WHISPER_MODEL=large-v3-turbo`: it is the default on every platform and backend. Valid values are `tiny`, `base`, `medium`, `large-v3-turbo` and `large-v3`. The installers download only the turbo file, so with whisper.cpp a different model needs its `ggml-<model>.bin` in the models folder first. The setup speed check may step an installer default down to `base` on a slow Mac. More: [MODELS.md](MODELS.md).

<a id="faq-hoe-switch-ik-van-mlx-whisper-naar-whisper-cpp-of-andersom"></a>
### Q: How do I switch from mlx-whisper to whisper.cpp (or vice versa)?

Set `WHISPER_BACKEND=whisper.cpp` (default) or `mlx-whisper` in `.env` and restart. The same `WHISPER_MODEL` aliases work on both. mlx-whisper is Apple Silicon only and experimental; whisper.cpp is the default and the tuned path.

<a id="faq-model-download-faalt-geen-internet-huggingface-rate-limit"></a>
### Q: Model download fails (no internet / HuggingFace rate limit)

The one-line install resumes the 1.5 GB download and removes a file whose SHA-256 does not match. OnCue.app downloads at first start with progress, resumes from the `.part` file, verifies the SHA-256 and offers **Try again**. A custom `ONCUE_MODEL_URL` needs `ONCUE_MODEL_SHA256` next to it. A full disk stops it with "Disk full". See [TROUBLESHOOTING.md](TROUBLESHOOTING.md#problem-whisper-model-download-stalls-or-fails).

<a id="faq-transcriptie-is-traag-lagging-achter-audio"></a>
### Q: Transcription is slow (lagging behind audio)

The model is too heavy for live use on this Mac. After the first download a speed check already swaps an installer default for `base` on a slower Mac; you can set `WHISPER_MODEL=base` yourself, or record with the notetaker, which transcribes after the call. More `WHISPER_CPP_THREADS` does not help on Apple Silicon ([BENCHMARKS.md](BENCHMARKS.md)). Steps: [TROUBLESHOOTING.md — too slow for live transcription](TROUBLESHOOTING.md#problem-slow-mac-live-transcription).

<a id="faq-engels-wordt-getranscribeerd-terwijl-gesprek-in-nederlands-is"></a>
### Q: English is transcribed while the conversation is in Dutch

Live calls are Dutch until you choose a call language, and the Whisper language follows it. Pick it under "Language of your calls" in Settings, or set `CALL_LANGUAGE` (`en`, `nl`, `de`) together with `CALL_LANGUAGE_SOURCE=user` in `.env` and restart. A `CALL_LANGUAGE` without that marker is no choice. Also check that `WHISPER_LANGUAGE` is unset: it overrides the transcriber.

## Category 6 — LLM problems

<a id="faq-llm-api-call-faalt-401-unauthorized"></a>
### Q: LLM API call fails (401 unauthorized)

The key does not match the service. The public tier is OpenRouter (`OPENROUTER_API_KEY`). Check the key in the AI tab of the settings window or in `.env`, then restart. Never paste a key into a chat or a ticket.

<a id="faq-llm-detectie-is-traag-timeout-na-3s"></a>
### Q: LLM detection is slow / times out after 3s

The LLM timeout is `LLM_TIMEOUT_MS=7000` (Ollama has a 90 second floor). Without a key, live detection is embedding-only and needs no LLM at all, so a slow detection with provider `none` is not an LLM problem. Measured latencies: [BENCHMARKS.md](BENCHMARKS.md).

<a id="faq-ik-wil-lokale-llm-via-ollama-gebruiken-hoe"></a>
### Q: I want to use a local LLM via Ollama — how?

Set `LLM_PROVIDER=ollama` and `LLM_MODEL` to a model you pulled (the setup list in `config/llm_models.yaml` offers `qwen2.5:7b`, `llama3.2:latest` and `mistral:7b`, for example `ollama pull qwen2.5:7b`). `OLLAMA_BASE_URL` defaults to `http://localhost:11434/v1`, the key stays empty and nothing leaves the Mac. Ollama calls get a floor of 90 seconds, so expect it to suit the post-call summary better than live cues; live detection works without any model.

<a id="faq-gemma-qwen-llama-welke-werkt-het-best-voor-nederlands"></a>
### Q: Gemma / Qwen / Llama — which works best for Dutch?

No Dutch quality ranking of local models has been measured, so none is recommended here. [BENCHMARKS.md](BENCHMARKS.md) names `gemma-3n-e4b` as the best small local summariser on opportunity recall, which is not a Dutch comparison, and it is not in the setup list of `config/llm_models.yaml` (`qwen2.5:7b`, `llama3.2:latest`, `mistral:7b`). Try your candidates on one Dutch recording of your own, with `CALL_LANGUAGE=nl` and `CALL_LANGUAGE_SOURCE=user` so the summary follows the call language.

<a id="faq-llm-kosten-lopen-op-hoe-monitor-ik-dit"></a>
### Q: LLM costs are rising — how do I monitor this?

OnCue shows no spend figure: read it at your provider (for OpenRouter its credit page). To limit it: keep `LLM_PROVIDER=none` (live detection then runs on embeddings only and nothing is sent), choose "None" for a recording, lower a task's `<TASK>_LLM_MAX_OUTPUT_TOKENS` (for example `SUGGESTIONS_LLM_MAX_OUTPUT_TOKENS`), use a cheaper `REPORT_LLM_MODEL` or switch report enrichment off with `REPORT_LLM_PROVIDER=none`. `LLM_FALLBACK_MODELS` lists OpenRouter models tried when the first fails: keep it short. All of these are in `.env.example`.

## Category 7 — Pre-call setup

<a id="faq-ik-moet-elke-keer-dezelfde-instellingen-invullen-kan-dat-niet-slimmer"></a>
### Q: I have to enter the same settings every time — can't that be smarter?

The setup screen remembers its last choices (preset, modules, AI service, call medium) in the browser, per browser: a private window or another browser starts empty. Defaults for every start (`LLM_PROVIDER`, `LLM_MODEL`, `CALL_LANGUAGE`, `WHISPER_MODEL`) go in `.env`. The Presets bar loads `discovery`, `full_demo`, `coaching_only`, `pitch` or `notetaker` (`config/presets.yaml`); there is no save-preset button, so your own "discovery" or "demo" variant is an extra entry in that file. An update carries over only `.env`, `data/` and `.tools`: keep a copy of the file.

<a id="faq-context-docs-uploaden-faalt"></a>
### Q: Context-docs upload fails

Only `.txt`, `.json` and `.md` files up to 10 MB are accepted: PDF and DOCX are refused as "Unsupported file type", a larger file with "File too large". Convert the document to text first; the setup screen shows the upload-failed message with the file name.

<a id="faq-hoe-voeg-ik-eigen-case-slides-toe"></a>
### Q: How do I add my own case slides?

Slides shown during a call are a Pro feature (`presentation.dynamic_slides`). The example cases in `scripts/seed_cases.py` show the format of a case.

<a id="faq-hoe-voeg-ik-eigen-pijnpunten-toe-bovenop-de-standaard-12"></a>
### Q: How do I add my own pain points (on top of the standard 12)?

`config/pain_points.yaml` (Dutch), `config/pain_points_en.yaml` and `config/pain_points_de.yaml` hold 12 routes each, and the call language (`CALL_LANGUAGE`) picks the file. Add a route in the same shape: a `name`, a `label` and about five example sentences under `utterances`, written in the language of the call, then restart OnCue. An update installs a fresh copy and carries over only `.env`, `data/` and `.tools`: keep a copy of your file. Other conversation types: [PRESETS.md](PRESETS.md).

## Category 8 — Privacy & security

<a id="faq-gaat-mijn-audio-naar-een-cloud"></a>
### Q: Does my audio go to a cloud?

No, not by default. Audio capture and transcription run on your Mac. Audio leaves it only through two opt-in routes: `WHISPER_BACKEND=groq`, or a `WHISPER_CPP_SERVER_HOST` that is not loopback. A conversation set to `local` or `tenant` refuses both. Text for summaries goes to an LLM only if you chose a provider; the default is none. Details: [PRIVACY.md](PRIVACY.md).

<a id="faq-slaat-oncue-stemprofielen-op"></a>
### Q: Does OnCue store voice profiles or recognise people by voice?

No. Diarization labels speakers anonymously within one recording (`SPEAKER_00`, ...) and no voice embedding is stored. Your own side is known from the microphone channel. Details and the GDPR article 9 reason: [ARCHITECTURE_BOUNDARIES.md — Speaker boundary](ARCHITECTURE_BOUNDARIES.md#speaker-boundary-no-voice-profiles-are-stored).

<a id="faq-kan-ik-100-lokaal-draaien-geen-internet"></a>
### Q: Can I run 100% locally (no internet)?

Yes. `LLM_PROVIDER=none` is the default, so detection, talk-time, transcript and the report run on your Mac without any key. Internet is needed once for the first-run downloads (the speech model and the embedding model, about 470 MB). A Pro license adds a revocation check at most once per 7 days.

<a id="faq-is-dit-avg-compliant-voor-nederlandse-klanten"></a>
### Q: Is this GDPR-compliant for Dutch customers?

OnCue is built to be used in a GDPR-compliant way, but you are the data controller and compliance depends on your set-up. By default transcription and detection are local and no voice profile is stored; a cloud route is opt-in per conversation. Read [Architecture: local versus cloud](PRIVACY.md#architecture-local-versus-cloud), [Consent for recording](PRIVACY.md#consent-for-recording), [Retention periods](PRIVACY.md#retention-periods) and the [PRIVACY FAQ](PRIVACY.md#frequently-asked-questions). This is not legal advice.

<a id="faq-hoe-informeer-ik-de-prospect-over-opname-transcriptie-praktijken"></a>
### Q: How do I inform the prospect about recording/transcription practices?

Tell the other party before you press Record: OnCue does not do that for you. It can keep a record that you did: `CONSENT_TIER` is `audit` (default), `soft` or `strict`, where `strict` starts only after explicit consent ([Configurable consent tier](PRIVACY.md#configurable-consent-tier)). If they object, do not record: `NOTETAKER_KEEP_AUDIO=false` deletes the WAVs once the transcript is written, but the notetaker still records during the call ([PRIVACY FAQ](PRIVACY.md#frequently-asked-questions)).

<a id="faq-kan-ik-call-data-delen-met-mijn-crm-zonder-cloud"></a>
### Q: Can I share call data with my CRM without cloud?

There is no built-in CRM connection. Report delivery hands each finished report to your own automation: to a folder (`REPORT_DELIVERY_DIR`, Free) or to an HTTP endpoint such as an n8n webhook (`REPORT_DELIVERY_ENDPOINT`, Pro). A folder on your own disk or share keeps everything local. See [ARCHITECTURE_BOUNDARIES.md](ARCHITECTURE_BOUNDARIES.md).

## Category 9 — Productivity & integration

<a id="faq-hoe-integreer-ik-dit-met-hubspot-pipedrive-verwijs-naar-pro"></a>
### Q: How do I integrate this with HubSpot / Pipedrive?

There is no direct HubSpot or Pipedrive connection. Use report delivery (`REPORT_DELIVERY_DIR` for a folder, Free; `REPORT_DELIVERY_ENDPOINT` for a webhook, Pro) and let your own automation, for example n8n, create the CRM record from the report.

<a id="faq-werkt-dit-met-zoom-teams-meet-bluejeans"></a>
### Q: Does this work with Zoom / Teams / Meet / BlueJeans?

Yes. The default AudioTee tap (`tap_all`) records the output of every app, so you do not select a meeting app. Your own voice comes from the microphone.

<a id="faq-werkt-dit-op-windows-linux-ipad"></a>
### Q: Does this work on Windows / Linux / iPad?

**What you see:** You want to know whether OnCue also runs outside macOS.
**Why this happens:** macOS is the stable main platform; Windows is a separate track with its own audio-capture path (WASAPI instead of AudioTee/BlackHole). Linux and iPad/iOS are not (yet) on the map.
**Status per platform:**
1. **Windows:** experimental. It captures with WASAPI loopback, so no virtual audio device is needed, and installs with one command: `scripts\install.ps1` with `-Profile notetaker` (default, recording and transcription) or `-Profile full` (adds pain-point detection). Capture and transcription ran on physical hardware ([#148](https://github.com/Vinix24/OnCue/issues/148)); a live call with detection is not verified on Windows hardware yet. See [INSTALL.md#windows](../INSTALL.md#windows).
2. **Linux:** on the roadmap, no supported audio-capture backend yet.
3. **iPad / iOS:** not planned — the architecture (macOS Core Audio process-tap, Windows WASAPI loopback, local whisper.cpp) requires a desktop OS.
**When this does NOT work:** For Windows-specific problems: see [TROUBLESHOOTING.md](TROUBLESHOOTING.md#problem-wasapi-loopback-capture-geeft-geen-audio-windows) or open a [GitHub issue](https://github.com/Vinix24/OnCue/issues). For macOS-only features (telephony capture) that you're missing on Windows: that's deliberate, see the Architecture section in the README.

<a id="faq-kan-ik-meerdere-calls-per-dag-doen-zonder-telkens-opnieuw-opstarten"></a>
### Q: Can I do multiple calls a day without restarting each time?

Yes. Press Record and Stop as often as you like; OnCue keeps running between recordings and a finished recording waits its turn for transcription. A recording also stops by itself after 120 seconds of silence on both tracks (see [My recording stopped by itself](#faq-mijn-opname-stopte-vanzelf)).

<a id="faq-hoe-export-ik-call-rapporten-naar-notion-obsidian-email"></a>
### Q: How do I export call reports to Notion / Obsidian / email?

The report page has **Download PDF** (the browser's print dialog: choose Save as PDF; nothing leaves the Mac). Files you can copy: `data/sessions/<time>/transcript.md` per recording, and `*_report.json` with `*_transcript.md` per report in `data/reports/` (base folder `~/OnCue`, or `~/Library/Application Support/OnCue` for the .dmg app). The library also downloads a transcript as `.md`, `.txt` or `.docx` and a summary as `.md` or `.docx`. There is no Notion, Obsidian or email connector: paste the Markdown into your vault or page, or attach the PDF or DOCX. CRM export: [HubSpot / Pipedrive](#faq-hoe-integreer-ik-dit-met-hubspot-pipedrive-verwijs-naar-pro).

## Category 10 — Error messages & diagnostics

<a id="faq-port-8760-already-in-use-wat-nu"></a>
### Q: "Port 8760 already in use" — what now?

Step-by-step diagnosis and fix: [TROUBLESHOOTING.md — Port 8760 already in use](TROUBLESHOOTING.md#problem-port-8760-already-in-use).

<a id="faq-data-logs-runtime-log-is-leeg-bevat-errors"></a>
### Q: The log is empty / contains errors — and which log is it?

There are two, and they are not interchangeable.

- **`data/logs/copilot.log`** is the application log. Every module writes to it
  through `core/logging.py`, on every launch route, always. This is the one you
  want in almost every case.
- **`data/logs/runtime.log`** is only the captured stdout of the backend
  process, and only when you started it with `bash scripts/start.sh` or through
  the launchd autostart agent. Start OnCue by opening `~/Applications/OnCue.app`
  and this file is never written at all, so an empty or months-old
  `runtime.log` is normal rather than a symptom.
- **`data/logs/mcp-bridge.log`** exists once you have used the MCP bridge (Pro).

If `copilot.log` itself is empty, the backend never started. Run
`bash scripts/oncue_chain.sh check`: it reports whether the hub is up, which
checkout owns it, and whether these log files are present and writable.

Step-by-step diagnosis and fix: [TROUBLESHOOTING.md — Module crashes silently](TROUBLESHOOTING.md#problem-module-crashes-silently).

<a id="faq-websocket-connection-keeps-closing"></a>
### Q: Websocket connection keeps closing

One server serves the dashboard, the API and the sockets on `WS_HUB_PORT` (default 8760); `RECORDER_PORT` no longer exists. A socket that keeps closing means the server restarted or stopped, or another program holds the port. `lsof -nP -iTCP:8760 -sTCP:LISTEN` must show one process; the dashboard reconnects within 30 seconds once the server is back. See [Port 8760 already in use](#faq-port-8760-already-in-use-wat-nu) and [the log](#faq-data-logs-runtime-log-is-leeg-bevat-errors).

<a id="faq-hoe-reset-ik-alles-naar-een-schone-staat"></a>
### Q: How do I reset everything to a clean state?

Quit OnCue first. One call: `.venv/bin/python scripts/purge_session.py --session-id <id>` from `~/OnCue` (a dry run until you add `--confirm`). Everything older than N days: `DATA_RETENTION_DAYS` with `scripts/retention_purge.py --confirm`. A full reset of calls: move the `data` folder (`~/OnCue/data`, or `~/Library/Application Support/OnCue/data` for the .dmg app) to the Trash; keep `.env`, it holds your settings. The setup screen's remembered choices live in the browser: clear the site data for `localhost:8760`. Program files: run the one-line install again. Locations: [PRIVACY.md](PRIVACY.md).

## Category 11 — Upgrade & maintenance

<a id="faq-hoe-update-ik-naar-een-nieuwe-versie"></a>
### Q: How do I update to a new version?

**One-line install:** run the same line again. A newer release is installed next to the old one, `.env`, `data/` and `.tools` are carried over, and the old version stays as `~/OnCue.previous`. **.dmg:** download the new `.dmg` and drag OnCue to Applications again; your data in `~/Library/Application Support/OnCue` stays. Do not update right before a call.

<a id="faq-waar-staat-mijn-data-opgeslagen-voor-backups"></a>
### Q: Where is my data stored? (for backups)

- One-line install: `~/OnCue/data/` with `sessions/` (recordings), `reports/` and `logs/`.
- .dmg app: `~/Library/Application Support/OnCue/data/` with the same folders.
- `~/.oncue/repo-path` only points the launcher at the checkout; it holds no call data.

Back up those folders and your `.env`. The full table is in [PRIVACY.md](PRIVACY.md).

<a id="faq-kan-ik-oude-calls-opschonen-om-ruimte-te-besparen"></a>
### Q: Can I clean up old calls to save space?

Set `DATA_RETENTION_DAYS` (0 is off): a sweep removes older data once at start (`scripts/retention_purge.py` runs it by hand). For one call run `scripts/purge_session.py --session-id <id>`. Notetaker recordings in `data/sessions/<time>/` are removed by the same sweep except a folder that is still recording or waiting for transcription; to delete one sooner, remove that folder. Details: [PRIVACY.md](PRIVACY.md).

### Q: Why is my recording named after a meeting?

**What you see:** A new recording carries the title of a calendar item instead of "Call 14:02".
**Why this happens:** "Use calendar for names" is switched on in the Recording tab (`CALENDAR_CONTEXT_ENABLED`). A recording that starts within 10 minutes of a call item gets that item's title. Nothing leaves this computer.
**Fix it yourself:** Rename the recording in the library after it ends (that wins), or switch the setting off in the Recording tab.

## Category 12 — Notetaker and the app (1.0)

<a id="faq-waar-staan-mijn-opnames-en-transcripten"></a>
### Q: Where are my recordings and transcripts?

OnCue opens on the library of recordings. Each notetaker recording is a folder `data/sessions/<time>/` with both audio tracks, `metadata.json` and, after transcription, `transcript.md`; the report and its `_transcript.md` copy are in `data/reports/`. The base folder is `~/OnCue` for the one-line install and `~/Library/Application Support/OnCue` for the .dmg app. See [Where is my data stored?](#faq-waar-staat-mijn-data-opgeslagen-voor-backups).

<a id="faq-geen-transcript-na-stop"></a>
### Q: There is no transcript after Stop

The page shows the reason, and the session folder holds `transcription-failed.txt`; details are in `recorder.log`. Usual causes: `whisper-cli` is missing or the disk is full. While the speech model is still downloading (or its download failed) the recording is not marked failed: it shows "Waiting for the speech model" and is transcribed once the model is there. Steps: [TROUBLESHOOTING.md](TROUBLESHOOTING.md#problem-no-transcript-after-stop).

<a id="faq-de-opnamebalk-ontbreekt"></a>
### Q: The recording bar is missing or says "connection lost"

The hotkey `ctrl+option+r` (`BAR_HOTKEY`) starts and stops a recording from anywhere. "The recording bar is missing. OnCue continues without it." is a notification only; recording works from the library. "Connection lost" means the bar cannot reach the server: check that `http://127.0.0.1:8760/` opens. See [TROUBLESHOOTING.md](TROUBLESHOOTING.md#problem-the-recording-bar-shows-connection-lost-or-is-missing).

<a id="faq-mijn-opname-stopte-vanzelf"></a>
### Q: My recording stopped by itself

Auto-stop: the notetaker stops when both tracks stay quiet for 120 seconds. The clock starts at the first sound, so a recording that is silent from the start never stops by itself; use **Stop**. What was recorded is kept and transcribed. Change it with `RECORDER_AUTOSTOP_SILENCE_SECONDS` (at least 90, `0` is off). See [TROUBLESHOOTING.md](TROUBLESHOOTING.md#problem-recording-stopped-by-itself).

<a id="faq-hoe-installeer-ik-de-dmg"></a>
### Q: How do I install the .dmg, and why does the first start take long?

Download `OnCue-<version>-arm64.dmg` from the latest release, open it, drag OnCue to Applications and open it; allow the microphone and system-audio recording. The speech model downloads at the first start with a progress bar, and Record stays disabled until it is there. A check of the signed .dmg on a clean Mac is still pending ([KNOWN_ISSUES.md](../KNOWN_ISSUES.md)). Steps: [INSTALL.md](../INSTALL.md#download-the-app-dmg-for-everyone).

<a id="faq-welk-spraakmodel-gebruikt-mijn-mac"></a>
### Q: Which speech model does my Mac use?

`large-v3-turbo` by default. After the first model download a speed check transcribes four short clips once. On a slower Mac an installer default may be replaced by `base`, and if live transcription cannot keep up, use **Record**, which transcribes after the call. A model you chose yourself is never replaced. See [TROUBLESHOOTING.md](TROUBLESHOOTING.md#problem-slow-mac-live-transcription) and [MODELS.md](MODELS.md).

<a id="faq-wat-werkt-zonder-sleutel"></a>
### Q: What works without any key, and is live coaching free?

Recording, local transcription, the library, live detection of pain points and objections, talk-time coaching and the transcript. The report is written without LLM enrichment, and a summary needs an AI service. Live coaching is free (`coaching.live` is in the Free tier). Pro adds licensed extras such as the phone-call tap, slides during a call and the HTTP report endpoint; see [FEATURES.md](FEATURES.md).

<a id="faq-hoe-werken-ai-services-en-none"></a>
### Q: How do AI services and "None" work?

You add AI services, each with its own key, in the AI tab of the settings window, and pick one default or "None". A recording can choose its own service, or "None", when it starts (library and bar); that choice handles its summary and report, while the live help follows the default. With "None" the recording is not sent to any AI service and no summary is generated. See [FEATURES.md](FEATURES.md).

<a id="faq-pause-and-markers"></a>
### Q: How do pause and markers work during a recording?

Pause, resume and Marker are on the recording bar and in the menu bar. During a pause nothing is written, so the recording skips it and both tracks stay equally long; `metadata.json` keeps the pauses (`pauses`). A marker is a point in recording time (`markers`, `offset_ms`) and appears in `transcript.md` as its own line between the segments at that moment: `Marker 12:34` (Dutch: `Markering 12:34`). A marker set during a pause gets the moment the pause began; the silence auto-stop clock stands still while paused.

<a id="faq-system-audio-lost-reconnecting-gave-up"></a>
### Q: What do "System audio lost", "Reconnecting" and "gave up" mean?

The system track delivered only exact zeros for 30 seconds after it had carried audio, so the other side is not being recorded. OnCue reconnects by itself (3 attempts) and says when it recovered; `transcript.md` gets "System audio lost, the other side is not recorded from here" and later "System audio recorded again". What was said in between is not in the transcript. "Gave up" means still zeros after 3 attempts: check the sound output (a sleeping headset, another output), then stop and start the recording. "No system audio has been heard yet" is a warning only: the call probably does not play through this Mac. Steps: [TROUBLESHOOTING.md](TROUBLESHOOTING.md#problem-system-audio-lost-or-missing).

<a id="faq-open-questions-and-pdf-download"></a>
### Q: What is the "Open questions" block, and how do I download the report as PDF?

"Open questions" lists questions still open at the end of the call, as written by the AI summary, so it is shown only when the call left some and an AI service made the summary (with "None" there is no block). The same list is in the library summary and in the `summary.md` and `summary.docx` downloads. On the report page **Download PDF** opens the browser's print dialog with a print layout without the controls: choose Save as PDF. Nothing leaves the Mac.
