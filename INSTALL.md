# OnCue — Installation Guide

For macOS (the stable, primary platform): the one-line install for everyone, a developer route (Path 2) and a pipx route (Path 1). Windows has its own path, see [Windows](#windows) below.

**System requirements (macOS):**
- macOS 14.2 (Sonoma) or newer. AudioTee, the system-audio tap, needs it (`vendor/audiotee/Package.swift`). Telephony capture (`PROSPECT_SOURCE=audiotee_call`, a Sales Pro feature) also needs 14.2
- Apple Silicon (M1/M2/M3/M4). Intel Macs are not supported: the speech engine `mlx-whisper` is a required dependency and does not run on Intel, and the installer refuses an Intel Mac
- At least 5 GB free disk space (the install folder measured 4.2 GB)
- 8 GB RAM minimum, 16 GB recommended
- BlackHole 2ch for system audio capture (free), only needed if you use the manual `blackhole` fallback. The default AudioTee tap needs no virtual device

---

## Download the app (.dmg), for everyone

1. Download `OnCue-<version>-arm64.dmg` from the [latest release page](https://github.com/Vinix24/OnCue/releases/latest). The `.sha256` file next to it lets you check the download with `shasum -a 256 -c`.
2. Open the .dmg and drag **OnCue** to **Applications**. OnCue is one Mac app: its own windows (first start, library, settings and the recording bar) open inside it, with no browser tab. When the app started the server, quitting the app stops it, and it asks first while a recording is running.
3. Open **OnCue** from Applications. macOS asks for the microphone and for system-audio recording: click Allow.
4. The speech model downloads at the first start, so the first start takes a while. Then OnCue opens on your library of recordings. Press **Record** to take notes. The **Live coach** button in that window switches the coach on and opens the coach screen; **Open coach screen** in the app menu leads back to it. **Start Call** on the coach screen starts a recording with the coach, or joins the running one. The coach screen's **Transcription** button switches the coach off and goes to the recorder page. Switching never restarts a recording.

The .dmg is the official Mac app: signed with a Developer ID and notarised by Apple. An earlier signed build was installed from Finder and used on a clean MacBook Air on 18 December 2026. The app keeps its data in `~/Library/Application Support/OnCue`, separate from a one-line install in `~/OnCue`. Used an earlier version? The old `SalesCopilot` data folder and the old `SALES_COPILOT_*` setting names are still picked up: the folder is moved to `OnCue` automatically on first start (if it cannot be moved, it keeps being used), and the old settings are still read. OnCue is one server on one port (8760, or `WS_HUB_PORT`): if an OnCue already runs, the app attaches to it and does not start a second one. Older versions used port 8780 for the notetaker; that port is gone, so use the library on 8760.

**Open OnCue at login** is an explicit setting, off until you switch it on: **Settings > Appearance > Open OnCue at login** in the app. macOS may ask you to approve it in **System Settings > General > Login Items**. A start at login opens no window; open OnCue yourself to see the library. This is separate from the question "Record this call?" for automatic call detection (see [docs/FEATURES.md](docs/FEATURES.md)).

## One line in Terminal, the second route

Prefer Terminal? Open it (Cmd+Space, type `Terminal`, Enter), paste this line and press Enter:

```bash
/bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Vinix24/OnCue/main/scripts/bootstrap.sh)"
```

It checks your Mac, downloads OnCue into `~/OnCue`, installs it, and ends with a status block and the app `~/Applications/OnCue.app`. Everything it prints is also written to `~/Library/Logs/OnCue/install-<timestamp>.log`. The line is idempotent: run it again after an interruption or to update. `.env` and `data/` stay as they are.

Add `--dry-run` after the closing quote (`... )" bash --dry-run`) to see every step and which route would run, without changing anything.

**Two routes, chosen for you:**

| Route | When | What it does | What you do |
|---|---|---|---|
| **Release** (default) | The latest GitHub release carries the prebuilt programs | Downloads the release source, the checksum-verified prebuilt speech and audio programs, and a private Python (`uv`) kept inside `~/OnCue/.tools`. Nothing is compiled | Nothing. No password, no Apple window, no Homebrew |
| **Build** (fallback) | The release has no prebuilt programs or they cannot be downloaded, or `~/OnCue` is a git checkout | Installs Apple's command line tools and Homebrew when missing, clones the repo and compiles whisper.cpp and AudioTee | Click "Install" in Apple's window and type your Mac password for Homebrew. Terminal says when this route is taken |

**What the release route downloads (measured once on one Mac, fast connection):** OnCue source about 19 MB and the prebuilt programs 2.5 MB from the GitHub release, `uv` 0.9.0 from astral.sh, Python 3.11 about 18 MB via uv, the Python packages about 1.3 GB from the Python package index, and the speech model 1.5 GB from Hugging Face. About 2.8 GB in total. That install took 55 seconds. The download dominates, so on a slower home connection expect several minutes, up to about 15. A second run downloads nothing and takes about 6 seconds. The install folder measured 4.2 GB with `du -sh`; on APFS the real use is lower. Keep at least 5 GB free. The build route takes about 5 to 15 minutes the first time.

**Gatekeeper.** The one-line route has no Gatekeeper step. Nothing is downloaded through a browser, so macOS puts no quarantine mark on it. There is no "right-click > Open" and no "Open Anyway". The app is ad-hoc signed on your own Mac, not notarized by Apple.

**First launch.** Open `~/Applications/OnCue.app` (or Launchpad). It starts the one OnCue server and opens the library in your browser at `http://127.0.0.1:8760/` (this route has no app shell; the browser is the window). macOS asks for the microphone and for system-audio recording: click Allow. Press **Record**, and after **Stop** OnCue writes `transcript.md` into `~/OnCue/data/sessions/<time>/`. The **Live coach** button switches the coach on and opens the coach screen. There is no mode question at start.

**An AI assistant can do this for you.** Give it this prompt: `Install OnCue on my Mac. First read https://raw.githubusercontent.com/Vinix24/OnCue/main/docs/INSTALL_WITH_AI.md and follow those steps exactly. Tell me if I have to click something or type my password.` The guide it follows is [docs/INSTALL_WITH_AI.md](docs/INSTALL_WITH_AI.md).

**Remove OnCue.** Delete the folder `~/OnCue` (the release route keeps uv, its cache and Python in `~/OnCue/.tools`), `~/Applications/OnCue.app`, `~/.oncue` and, if you want, `~/Library/Logs/OnCue`. That deletes your transcripts in `~/OnCue/data/sessions` too, so copy them out first. The build route also installed Apple's command line tools and Homebrew; those stay.

---

## Path 1: Power-user (pipx)

Best for developers who want a clean, isolated install that stays out of the system Python.

**Prerequisites:** `pipx` installed (`brew install pipx`)

```bash
pipx install "git+https://github.com/Vinix24/OnCue.git#egg=oncue[smart]"
oncue start
```

`oncue start` (the same as `oncue`) starts the one OnCue server and opens the library in your default browser. The library is the home screen; from it you record, browse, import and download. The Live coach has two more pages on the same port:
- `http://localhost:8760/dashboard` — private coaching UI (the **Live coach** button in the library switches the coach on and opens it)
- `http://localhost:8760/presentation` — Reveal.js deck to screen-share to your prospect (open this tab yourself and share it)

If the browser doesn't open, go to `http://localhost:8760` manually.
To keep the browser from opening automatically, set `ONCUE_NO_BROWSER=1`.

**To update:**
```bash
pipx reinstall oncue
```

Use `reinstall`, not `upgrade`. This install tracks the git branch, whose version
number changes per release, not per commit. `pipx upgrade` asks pip, pip sees the
same version it already has, and stops — it prints "already at latest version"
and installs nothing. That is silent for new code and silent in a second way for
new commands: the `bin/` wrappers for anything under `[project.scripts]` are
written at install time only, so a command added since your install never
appears, with no error to notice. `pipx reinstall` rebuilds from the branch head
and writes them.

**To uninstall:**
```bash
pipx uninstall oncue
```

**Limitation:** the Whisper model download and AudioTee build happen on first `oncue start`. The first run takes 3-5 minutes on a clean machine.

---

## Path 2: Developers (git clone + install.sh)

For people who want a git checkout. The script is idempotent, so it is safe to run twice. It needs Apple's command line tools (a real toolchain: `git` and `swift` alone are not enough) and Homebrew, and it builds whisper.cpp and AudioTee locally. The one-line install above runs this same script when it takes the build route.

```bash
git clone https://github.com/Vinix24/OnCue.git
cd OnCue
bash scripts/install.sh
```

The installer prints `[n/9]` steps and writes the detail to `~/Library/Logs/OnCue/install-<timestamp>.log`. It checks and installs:
1. macOS 14.2 or newer on Apple Silicon
2. Apple command line tools (it stops with the command `xcode-select --install` when they are missing)
3. Homebrew (offers to install it)
4. Python 3.11 (only 3.11, the version CI tests) and `cmake`, through Homebrew when missing
5. Virtual environment at `.venv/` and all Python dependencies (`pip install -e .[smart] -c constraints.txt`), pinned to the versions CI tests
6. AudioTee, built from the vendored Swift source into `bin/audiotee`
7. whisper.cpp backend: binary compiled from the vendored source plus its GGML model (large-v3-turbo, about 1.5 GB)
8. `.env` from `.env.example` if not already present, and the local data directories
9. The app `~/Applications/OnCue.app`, with `~/.oncue/repo-path` pointing at this checkout

It ends with a status block (`Transcriber`, `Audio capture`, `App`), each `OK` or `NOT OK` with the fix.

If the AudioTee build fails, the status block says so. Audio capture can then use BlackHole instead (see the BlackHole section below). Telephony/per-process capture (`PROSPECT_SOURCE=audiotee_call`) uses the same AudioTee binary but is a Sales Pro feature.

Nothing else is required. OnCue runs without an LLM and without editing `.env`. Only when you want summaries or live suggestions, add an LLM provider to `.env` (see [Choosing an LLM provider](#choosing-an-llm-provider)).

Then open `~/Applications/OnCue.app`, or start from the terminal:

```bash
.venv/bin/oncue start
# or
.venv/bin/python -m oncue
```

---

## Checking your setup

**Checking your setup before a real call.** From a checkout of the repo you can
run the preflight, which changes nothing and starts nothing:

```bash
bash scripts/oncue_chain.sh check
```

It answers, per line, whether the backend is up and which copy of OnCue owns it,
whether your install carries every command this version declares, whether
exactly one meeting app is running (which gates automatic call start; the tap
itself follows the whole system mix and needs no meeting app), whether AI
detection will be on for your
next call, and whether the logs are writable. Anything that is not OK comes
with the command that fixes it. `bash scripts/oncue_chain.sh up` runs the same
checks and then starts what is missing, so the only step left is starting the
call.

---

## Optional fallback: BlackHole audio routing

BlackHole is an **optional** fallback. The default AudioTee tap captures whole-system audio with no virtual device, so most users can skip this section. Set it up only if the AudioTee build failed or you explicitly run `AUDIO_CAPTURE_METHOD=blackhole`.

BlackHole 2ch is a free virtual audio driver that lets OnCue capture system audio (what your prospect says via Teams/Zoom/Meet) without recording to a file.

**Install:**
```bash
brew install --cask blackhole-2ch
```

**Configure (one-time, takes 2 minutes):**

1. Open **Audio MIDI Setup** (Spotlight: "Audio MIDI Setup")
2. Click `+` in the bottom left > **Create Multi-Output Device**
3. Check both your speakers/headphones and **BlackHole 2ch**
4. Name it "OnCue Output"
5. Right-click the new Multi-Output Device > **Use This Device For Sound Output**
6. Set **System Preferences > Sound > Output** to "OnCue Output"

Full walkthrough with screenshots: [docs/BETA_TESTER_GUIDE.md](docs/BETA_TESTER_GUIDE.md)

---

## Windows

Windows support is experimental; the Mac is the main platform. You install it with a script, [`scripts/install.ps1`](#developer-route-install-with-one-command). There is no official signed app.

OnCue supports Windows via a WASAPI loopback capture path (no virtual-audio-device install needed, unlike the macOS BlackHole route).

**Windows requirements:**
- Windows 10 2004+ or Windows 11 (WASAPI loopback + per-process loopback API)
- Python 3.11 to 3.14, 64-bit (3.13 verified working as of 2026-07-26). PyTorch, which the voice activity detection (Silero VAD) needs, published no Windows wheels for Python 3.15 when this was checked on 2026-10-22
- A headset — WASAPI loopback captures the whole system-output endpoint, not a single app; speakers cause echo/self-capture (OnCue removes the other side's echo from the post-call transcript and report, but a headset still gives the cleanest audio; live talk-time and the live dashboard are not filtered)
- The optional calendar names ("Use calendar for names") read a private ICS link with `icalendar` (BSD-2-Clause) and `recurring-ical-events` (LGPL-3.0-or-later). Both are in the `windows` extra, unmodified and separately installed; the installer ships their licence texts, and `THIRD_PARTY_LICENSES.md` lists them
- Telephony (phone-relay) audio is confirmed recordable on Windows via Stereo Mix, but whether it reaches the render pipeline OnCue's WASAPI tap reads from is unconfirmed — Stereo Mix and WASAPI loopback tap different points in the audio stack and can diverge; you must also start the session manually, since automatic call detection is macOS-only; see **Telephony capture** under Known Windows caveats below
- An NVIDIA GPU with 4+ GB VRAM if you want GPU-accelerated transcription (CPU-only transcription also works, see below)

### Windows installer (not published yet)

The repo can build a per-user installer (`packaging/windows/oncue.iss`, ADR-012). It is unsigned and no `.exe` is on the release page yet. Use the script below.

### Developer route: install with one command

This is the route for Windows. It runs from a clone or ZIP of the source and needs Python.

Open a normal PowerShell window (not as administrator) in the OnCue folder you cloned or unzipped, and run:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\install.ps1
```

`-ExecutionPolicy Bypass` holds for that one PowerShell process only. The execution policy of the machine stays as it is.

The script runs these steps in order. Running it again resumes where it stopped.

1. **Preflight, which changes nothing.** Windows version, CPU and cores, RAM, free disk space, Python 3.11 to 3.14 (64-bit), and whether pypi.org, github.com and huggingface.co answer. Run it on its own with `-PreflightOnly`. The script does not install Python. When Python is missing it prints the install command: `winget install -e --id Python.Python.3.13 --scope user` (no administrator rights needed), or the 64-bit installer from [python.org](https://www.python.org/downloads/windows/).
2. **A virtual environment in `.venv`** with the pip extras in the order of the manual route below, including the `--only-binary` route for litellm. The package is installed editable (`-e`). OnCue then keeps its data in the project folder, where a plain install would write it to `%LOCALAPPDATA%\OnCue`.
3. **Prebuilt whisper.cpp v1.9.1**, the CPU build `whisper-bin-x64.zip` from the [ggml-org releases](https://github.com/ggml-org/whisper.cpp/releases/tag/v1.9.1). The release ships no checksum file. The script checks the download against the sha256 digest GitHub publishes for that asset, pinned in the script.
4. **The model `large-v3-turbo-q8_0`** (874 MB), the value pick on CPU in [docs/BENCHMARKS.md](docs/BENCHMARKS.md). It is pinned to one revision of the Hugging Face repository and checked against its sha256.
5. **A `.env`** from `.env.example` with the Windows defaults: `AUDIO_CAPTURE_METHOD` left empty (wasapi is picked automatically), `WHISPER_CPP_THREADS` set to the physical core count minus one (between 2 and 8), `LLM_PROVIDER=none`, and the whisper.cpp paths. An existing `.env` is never overwritten. When it points at files that do not exist, the script prints the lines to put in.
6. **A final check**: OnCue imports in `.venv`, whisper.cpp transcribes two seconds of silence with the model, and the script prints the exact line to start OnCue.

| Option | What it does |
|---|---|
| `-Profile notetaker` (default) | Recording and transcription: `.[windows]` plus `aiosqlite`. The post-call report needs `aiosqlite`, and that report is what writes the transcript to `data\reports`. |
| `-Profile full` | Also pain-point detection: `.[windows]`, the litellm wheel, `.[detector]` and `aiosqlite`. The first call with detection downloads its embedding model (about 470 MB) to `%USERPROFILE%\.cache\huggingface`. |
| `-Model <name>` | Another model: `large-v3-turbo-q5_0`, `large-v3-turbo`, `large-v3`, `medium`, `medium-q8_0`, `small`, `small-q8_0` or `base`. On a CPU with fewer than four cores, `small-q8_0` keeps up better. |
| `-PreflightOnly` | Only the preflight. Writes nothing. |
| `-Uninstall` | Removes what the script installed, after you confirm. See below. |

**Notetaker profile and "AI detectie".** The dashboard has it on by default (label "AI detection" in English). The notetaker profile does not install the detection packages. You do not have to switch it off. At Start Call the dashboard shows a message that the detector module did not start, with the install command (`pip install ".[detector]" -c constraints.txt`). OnCue keeps running: talk time and live transcription work as normal. If "Post-call Report" fails to start for a missing package, you get the same kind of message with `pip install ".[slides]" -c constraints.txt`. Any other unexpected error ends OnCue with a message in the window and a non-zero exit code, and the details are in the log.

**Where everything lands.** `.venv\`, `.env` and `.oncue-win\` (whisper.cpp, models, the install log and an install manifest), all inside the project folder. pip's cache and temporary files are pointed into `.oncue-win` for the length of the run. No administrator rights, no registry or PATH changes.

**Start OnCue.** The installer prints this line with your folder filled in:

```powershell
Set-Location -LiteralPath 'C:\Users\you\OnCue'; .\.venv\Scripts\python.exe -m oncue
```

The browser opens the setup wizard. The library is at `http://localhost:8760/`; for a call with the Live coach, go to `http://localhost:8760/dashboard`. Stop OnCue with Ctrl+C in that PowerShell window.

**Uninstall.**

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\install.ps1 -Uninstall
```

It lists what it will remove and asks for confirmation first. It removes only what the script put down, as recorded in `.oncue-win\install-manifest.json`: `.oncue-win\`, `.venv` when the script created it, and `.env` when the script created it and it is unchanged since. It leaves `data\` and `.vnx-data\` (your sessions, reports and transcripts), the project folder and Python. Afterwards it reports, for the locations outside the project folder that an OnCue install or run could touch, whether anything appeared there since the install.

**GPU.** The script installs the CPU build of whisper.cpp. For an NVIDIA GPU, follow the cuBLAS route under the manual install below and point `.env` at those binaries.

**LLM provider.** Optional, as on macOS, and it builds on the full profile. Install the provider extra into the same environment, for example `.\.venv\Scripts\python.exe -m pip install -e ".[openai]" -c constraints.txt`, and set it in `.env` as described under [Add an LLM provider](#add-an-llm-provider-optional-summaries-and-suggestions).

The installer's protocol is in [docs/WINDOWS_TESTPLAN.md](docs/WINDOWS_TESTPLAN.md).

### Antivirus alert: IDP.Generic

During the Windows test on 2026-12-06, Norton's behaviour protection blocked `scripts/install.ps1` with `IDP.Generic`, rated high risk. This is a heuristic alert on the unsigned install script run with PowerShell's `-ExecutionPolicy Bypass`, not a known threat. Avast and AVG use the same detection engine and detection name.

1. Check that you downloaded the script from the [official OnCue GitHub repository](https://github.com/Vinix24/OnCue) or its [release page](https://github.com/Vinix24/OnCue/releases). Compare the published checksum where one exists.
2. After checking that you have the genuine script, restore the file from your scanner's quarantine and allow that file.
3. Run the installer again using the command above.

OnCue reports these false positives to the vendors.

### Manual install (fallback)

The steps the installer automates, for when the script stops on your machine or you want to run each step yourself.

Every `pip install` below carries `-c constraints.txt`. That file pins each package to the version `uv.lock` locks, which is what CI tests. Without it pip takes the newest release of every dependency, and a new major release can break a fresh install. Run the commands from the repository folder. You do not need `uv`.

```bash
pip install ".[windows]" -c constraints.txt
```

That's enough to boot a capture-only run — talk-time tracking and live transcription, no pain-point detection. The orchestrator (`src/oncue/__main__.py`) only imports the detector and reports modules from inside `_run_call()`, once a call actually enables them, so a plain `.[windows]` install never needs `litellm`, `instructor`, `semantic-router`, `sentence-transformers`, or `aiosqlite` just to start.

**Full install, with pain-point detection:**

```bash
pip install ".[windows]" -c constraints.txt
pip install "litellm>=1.83.10" --only-binary=:all: -c constraints.txt
pip install ".[detector]" -c constraints.txt
pip install aiosqlite --only-binary=:all: -c constraints.txt
```

**Why the four-step sequence for the full install:**

`litellm` cannot build from source on Windows — its sdist requires Rust/Cargo. Forcing `--only-binary=:all:` picks the pure-Python wheel instead, which installs cleanly. `.[detector]` pulls in `semantic-router`, `sentence-transformers`, and `instructor` (which depends on `litellm`, hence step 2 first). `aiosqlite` is needed by the reports/coaching import chain and lives in the `slides` extra, not in `windows` or `detector` — installing it separately closes that gap.

**Audio capture config:**
```env
AUDIO_CAPTURE_METHOD=wasapi
```
`wasapi` is the default on Windows — you can leave `AUDIO_CAPTURE_METHOD` unset and the copilot picks it automatically.

### Add transcription (prebuilt whisper.cpp binaries)

The `vendor/whisper.cpp` submodule is not pulled by `gh repo clone` or `git clone`, and building it on Windows requires a full C++ toolchain (CMake + MSVC). The simpler route is to download prebuilt binaries — no submodule, no build.

**GPU (cuBLAS) route:**

1. Download the **whisper.cpp v1.9.1 cuBLAS binaries** from the [ggml-org whisper.cpp releases](https://github.com/ggml-org/whisper.cpp/releases/tag/v1.9.1): `whisper-cublas-12.4.0-bin-x64.zip`. This bundle includes the CUDA runtime DLLs — no separate CUDA toolkit install needed.
2. Download the model file `ggml-large-v3-turbo.bin` (~1.55 GB) from the same release.
3. Extract both to a folder of your choice, then point OnCue at them in `.env`:

```env
WHISPER_BACKEND=whisper.cpp
WHISPER_MODEL=large-v3-turbo
WHISPER_CPP_BINARY=C:\path\to\whisper-bin\cublas\Release\whisper-cli.exe
WHISPER_CPP_SERVER_BINARY=C:\path\to\whisper-bin\cublas\Release\whisper-server.exe
WHISPER_CPP_MODEL_PATH=C:\path\to\whisper-bin\models\ggml-large-v3-turbo.bin
```

With a GPU, model warm-up takes ~3 seconds (tested on an RTX 2050 4 GB, large-v3-turbo loaded fully in VRAM).

**CPU-only route:**

Use the non-CUDA binaries from the same v1.9.1 release instead of the cuBLAS zip. All other steps are identical — set the same env vars, pointing `WHISPER_CPP_BINARY` and `WHISPER_CPP_SERVER_BINARY` at the CPU-only executables. Transcription will be slower but needs no GPU.

### Add an LLM provider (optional: summaries and suggestions)

Pain-point detection needs no LLM: it runs on local embedding routers. A provider adds summaries and suggestions.

```bash
pip install ".[openai]" -c constraints.txt
```

```env
LLM_PROVIDER=openrouter
OPENROUTER_API_KEY=your_key_here
```

The public tier runs through OpenRouter, which gives access to many models with one key. See [Choosing an LLM provider](#choosing-an-llm-provider) below. Only add `.[llm]` on Windows if you already have Rust/Cargo installed — without it, `pip install ".[llm]"` (or `.[smart]`/`.[full]`, which both include `llm`) fails with a `metadata-generation-failed` error on `litellm`.

### TLS / HTTPS inspection pitfall (corporate machines)

Machines behind a corporate firewall or antivirus that injects a root CA will hit download failures on every OpenSSL/schannel path:

- Model download via `curl` → `CRYPT_E_NO_REVOCATION_CHECK`. Workaround: `curl --ssl-no-revoke`.
- Python `urllib` downloads (including the embedding model for pain-point detection) → `CERTIFICATE_VERIFY_FAILED`. `pip` itself is unaffected (it uses `certifi`), but the embedding-model download at first startup will fail on these machines.
- `litellm` runtime model-cost fetch → `CERTIFICATE_VERIFY_FAILED` (non-fatal; falls back to a local backup).

Until an offline/bundled embedding model or a certifi-based downloader lands, pain-point detection cannot warm up on machines with TLS inspection. Tracked as a known gap.

The one-command installer downloads whisper.cpp and the model through .NET, which checks certificates against the Windows certificate store. A root CA that the company installed there is trusted, so those two downloads are not hit by this pitfall. The embedding-model download at first startup still is.

**Fallback capture route: `WINDOWS_CAPTURE_ROUTE=process`.** By default OnCue records the render endpoint (`WINDOWS_CAPTURE_ROUTE=endpoint`). If a call is missed on that route (for example a Phone Link call), set `WINDOWS_CAPTURE_ROUTE=process` in `.env`: OnCue then records everything Windows plays except OnCue's own audio, whichever device it plays on. It needs Windows build 20348 or newer; below that, or when Windows refuses the capture, OnCue warns and records nothing on that stream. It also warns when Windows has set the volume of OnCue's capture below 10% or muted it (fix it in the Windows volume mixer). This route is opt-in and not yet tested on Windows hardware.

### Known Windows caveats

**Telephony capture.** *A 2026-09-06 note in this section claimed the WASAPI level meter itself showed a relayed call — that was wrong. What moved was Windows' own `mmsys.cpl` level meter, not OnCue's, because OnCue was not running at the time.* Below is what is actually established, measured 2026-09-07 on Windows 11 build 26200.9278.

Measured: a phone call relayed over Bluetooth to the PC *is* recordable on that machine — captured via Stereo Mix (host MME), confirmed by WAV analysis (exact digital silence from 0-21s, then speech peaking at 0.69).

Not established: whether that audio ever passes through the render pipeline WASAPI loopback taps. Stereo Mix is a Realtek codec feature — it captures the codec's own output mix. WASAPI loopback taps a different point: the Windows audio engine's render pipeline. Those are usually the same signal, but not necessarily: if the Bluetooth stack mixes relayed call audio directly into the codec's mix without routing it through the audio engine, Stereo Mix would still catch it while WASAPI loopback would not, with nothing broken on either side. Which of the two is happening here is unknown, and it isn't a minor detail — Stereo Mix is off by default on most Windows machines and isn't available on every codec, so an OnCue that depended on it wouldn't behave the same across hardware. One measurement would resolve it: change the Windows default output device mid-call and check whether the relayed audio follows. If it does, it's routed through the audio engine and WASAPI loopback should see it; if it stays on the Realtek endpoint, it doesn't, and telephony audio won't reach OnCue's own tap on setups like this one.

Not established either: whether OnCue's own WASAPI loopback tap (`WasapiLoopbackStream`) catches that same relayed call. On this machine OnCue crashed about a second after start (root cause fixed in #224 — see below — but not re-verified on real Windows hardware), and a separate WASAPI-loopback probe in Audacity returned `-9996 (Invalid device)` on this Realtek endpoint. For a call carried by a PC app instead of a relayed phone (WhatsApp), OnCue's WASAPI loopback did capture signal — so the whole-endpoint tap works on this hardware for at least one audio source; telephony specifically remains unverified through OnCue itself.

What Windows does *not* have, independent of the above: (1) automatic call detection — the `avconferenced` process check the runtime autostart monitor uses on macOS to arm a session on its own has no Windows equivalent, since `avconferenced` is a macOS daemon — and (2) the per-process telephony tap (`PROSPECT_SOURCE=audiotee_call`, Sales Pro) that isolates call audio from the rest of the system mix on macOS; an explicit `audiotee_call` on Windows normalizes back to `blackhole`/WASAPI with a logged warning instead of failing. In practice: on Windows, start OnCue's capture manually before the call. Whether the relayed call ends up in the transcript is, per the above, not yet confirmed — treat it as untested until someone reports back on real hardware.

**Native crash ~1s after start — fixed in code, not yet re-verified on real hardware.** The 2026-09-06 field test hit a native crash (no Python traceback) about a second after "Audio transcriber started", on every audio configuration tried on that machine. Root cause: `soundcard`'s WASAPI recorder is a COM object bound to whichever thread creates it, and the reader thread that read it never joined that COM apartment — a cross-apartment violation. Fixed in #224 by moving the recorder's entire lifecycle (open, read, periodic re-attach, close) onto one COM-joined reader thread. A follow-up adversarial review (#227) found and fixed five further reader-thread lifecycle defects in that same fix — two of them regressions #224 itself introduced (a recorder handle leak on open-failure, and a `start()`/`stop()` race after a timed-out join), plus a COM-uninitialize call that could run without a matching init, a swallowed open-failure that never reached `tap_health` or the dashboard, and a COM join failure that could wedge `start()`/`stop()` forever. Both #224 and #227 are verified from source only, since no Windows host was available to confirm either fix on real hardware. The same field test found and fixed five other real-install defects (#223): the wheel didn't ship `dashboard/`/`presentation/`/`config/` for a plain (non-editable) `pip install` — this also affected the documented macOS pipx path — `httpx` was missing from the `windows` extra so transcription silently fell back to a backend that cannot run outside Apple Silicon, a blank `MIC_INPUT_DEVICE` crashed PortAudio, the shipped `.env.example` carried an override that defeated Windows auto-detection, and a zero-frame recording finalized silently. All five are fixed on `main`.

**Autostart monitor: the `pgrep` crash is fixed, and video-app auto-detection is now Windows-aware.** Process lookups dispatch on `sys.platform` (`_find_pid_win32` in `audio/capture.py`, backed by `tasklist`), so the monitor no longer throws `FileNotFoundError` polling on Windows. The built-in video-meeting candidate list is now platform-aware too (`_default_meeting_app_candidates()` in `audio/capture.py`): `chrome.exe`, `Teams.exe`, `ms-teams.exe` (both Teams client generations are checked), and `Zoom.exe` on Windows, versus `Google Chrome`/`Microsoft Teams`/`zoom.us` on macOS. Matching stays *exact* on both platforms, deliberately with no fuzzy fallback (see `resolve_meeting_app_target()`). Telephony-based auto-arm is still moot on Windows for the reason above (no `avconferenced`) — only the video-app trigger works there.

**WASAPI loopback follows the default output device — or a device you pin.** By default `WasapiLoopbackStream` follows whatever Windows currently calls the default playback device, and re-attaches automatically if that default changes mid-call (e.g. a Bluetooth headset connecting or disconnecting), logging the switch. If your call audio instead goes to a device that is *not* the Windows default (e.g. a headset selected inside Zoom but never set as the system default), you have two options: set that device as the Windows default before starting OnCue, or set `AUDIO_WASAPI_ENDPOINT_NAME` in `.env` to a substring of the device name (e.g. `Realtek` or `Headset`) to pin the tap to it regardless of what Windows calls the default — a pinned endpoint is never displaced by a later default-device change. A device that disappears mid-call (headset switched off, unplugged) no longer ends the system track: OnCue keeps the track running with silence and re-attaches to the new default within a few seconds, or to the pinned device once it is present again. Either way, use the dashboard's audio-level indicator to confirm the prospect stream is getting signal.

**First-chunk whisper onset.** The very first partial transcription segment may be garbled before the model settles. This is cosmetic and clears within the first few seconds of a call.

> **Preview.** The one-command installer was tested on Windows in October 2026. Earlier field tests are on record: physical hardware on 2026-07-26 (WASAPI loopback capture, 312/312 real-audio chunks; whisper.cpp GPU transcription on an RTX 2050 with cuBLAS; the full dashboard and transcript pipeline for a PC-app call, see [GitHub issue #148](https://github.com/Vinix24/OnCue/issues/148)) and a second field test on 2026-09-06/07 that led to the fixes in #223, #224 and #227.
>
> The limits that remain are the ones listed above: use a headset, start the session manually (automatic call detection is macOS-only), and telephony (phone-relay) audio is not confirmed to reach OnCue's WASAPI tap. Report what works and what does not, with your audio setup, on [GitHub Issues](https://github.com/Vinix24/OnCue/issues).

---

## Choosing an LLM provider

An LLM is optional. `LLM_PROVIDER=none` is the default: the live cues (embedding detection and talk-time) run fully local and no transcript text is sent anywhere. With a provider set, OnCue also uses it for window classification, a rolling summary, live suggestions and the post-call report. Never audio. What is sent per task is listed in [docs/PRIVACY.md](docs/PRIVACY.md). Set `LLM_PROVIDER` in `.env`:

| Tier | `LLM_PROVIDER` | Privacy |
|---|---|---|
| No LLM (default) | `none` | Nothing is sent |
| Local | `ollama` | Fully local |
| Own cloud tenant | `azure`, `vertex` | Stays in your own governed tenant |
| Public | `openrouter` | OpenRouter and the model provider behind it |

**Public tier (OpenRouter):** OpenRouter gives access to many models with one key, for example `anthropic/claude-haiku-4.5`. Public providers receive the text after the pattern-based PII filter, which is a safety net and not a guarantee (see [docs/PRIVACY.md](docs/PRIVACY.md)). Adding another public provider is a do-it-yourself extension.
```env
LLM_PROVIDER=openrouter
LLM_MODEL=anthropic/claude-haiku-4.5
OPENROUTER_API_KEY=your_key_here
```
Get key: https://openrouter.ai/keys

**Fully local (Ollama):**
```env
LLM_PROVIDER=ollama
OLLAMA_BASE_URL=http://localhost:11434/v1
OLLAMA_MODEL=qwen2.5:7b
```
Requires Ollama running locally. The `/v1` suffix is required (the OpenAI-compatible adapter POSTs to `<base>/v1/chat/completions`). Pain-point latency will be higher (2-8s vs 1-3s with cloud).

---

## Update

The start screen (the **Recordings** library page) has a **Check for updates** button. OnCue contacts GitHub only when you click it: never at import, at start, on a timer or when the page loads. The button tells you whether a newer version exists and, for your install route, what to do next (open the release page for the app, run the one-line install again, or pull and reinstall a checkout). Without a click, OnCue makes no request to its maker.

**Path 1 (pipx):**
```bash
pipx reinstall oncue
```
`pipx upgrade` short-circuits on an unchanged version number and then installs
nothing at all — see [Path 1](#path-1-power-user-pipx) above.

**One-line install:** run the line again. A newer release is installed next to the old one, `.env`, `data/` and `.tools` are carried over, and the old version stays as `~/OnCue.previous`. A git checkout in `~/OnCue` is updated with a fast-forward pull.

**Path 2 (git clone):**
```bash
cd OnCue
git pull
bash scripts/install.sh
```
The second step is not optional bookkeeping. `git pull` updates the source; only
the reinstall writes the `bin/` wrappers for commands the new version declares.

**Checking that an update actually landed:** from a checkout,
`bash scripts/oncue_chain.sh check` compares the commands declared in
`pyproject.toml` against the ones present in `.venv/bin` and names any that are
missing (line `1b. Entrypoints`).

---

## Troubleshooting

**"oncue: command not found" after pipx install**

Add pipx bin dir to your PATH:
```bash
pipx ensurepath
source ~/.zshrc
```

**Microphone permission denied**

macOS requires explicit permission. Go to **System Settings > Privacy & Security > Microphone** and enable it for `OnCue` or `applet` (the launcher), or for Terminal when you start OnCue from there. Without the system-audio permission (**Privacy & Security > Audio Recording**, or "System Audio Recording Only" on newer macOS) the other side of the call is silent without an error.

**"BlackHole not found" on startup**

Confirm BlackHole 2ch is installed (`brew install --cask blackhole-2ch`) and the Multi-Output Device is set as your system output. See the BlackHole section above.

**"No module named oncue"**

You are running the wrong Python. Use `.venv/bin/python` or `.venv/bin/oncue`, not the system `python3`.

**Pain points not detected during call**

Check your `.env`:
- Without an LLM (`LLM_PROVIDER=none`) only the local embedding path runs; set `LLM_PROVIDER` to enable LLM classification
- If a provider is set: API key present and valid
- `PAIN_POINTS_ENABLED=1` (default)

Then check the dashboard for error messages — they show the exact failure cause.

**Very high latency (>10s) on pain-point detection**

Switch to the public tier (OpenRouter) for faster responses. Ollama on 8 GB RAM with a 7B model typically adds 4-8s of latency per detection.

---

## Developer mode

If you want to modify the code and contribute, use development mode with the full dev dependencies:

```bash
git clone https://github.com/Vinix24/OnCue.git
cd OnCue
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[full,dev]" -c constraints.txt
pytest tests/
```

After a change to `uv.lock`, regenerate the constraints with `python scripts/constraints.py --write` (needs `uv` on your PATH) and commit both files. `python scripts/constraints.py --check` fails when they disagree, in CI and in `scripts/ci.sh`.

Run tests:
```bash
pytest tests/ -x
```

Lint:
```bash
ruff check src/ tests/
```

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for the technical design.
