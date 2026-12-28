# OnCue

[![CI](https://github.com/Vinix24/OnCue/actions/workflows/ci.yml/badge.svg)](https://github.com/Vinix24/OnCue/actions)
[![License: AGPL-3.0](https://img.shields.io/badge/License-AGPL--3.0-blue.svg)](LICENSE)
[![Version: 1.1.0](https://img.shields.io/badge/Version-1.1.0-blue)](CHANGELOG.md)

OnCue is a local notetaker for conversations, plus live coaching while you talk. It captures a call on your own computer, transcribes it there, and writes the full transcript to a file when the call ends. The live coaching shows talk-time balance, pain points, objections and buying signals as they come up. It is free and works without a key. English is the default screen language and live calls are Dutch by default; both are a setting ([Nederlands](#nederlands)).

**Website:** [oncueassistant.com](https://oncueassistant.com) · **Mac app (.dmg):** [latest release](https://github.com/Vinix24/OnCue/releases/latest)

Sales calls are one use, not the definition. Interviews, intake and discovery calls, coaching sessions and internal meetings run through the same pipeline. OnCue captures system audio instead of joining the call, so Teams, Zoom, Meet, Webex or a phone bridge all look the same to it, and no bot joins the meeting.

![The OnCue library: a list of recordings with folders, search and a Record button](docs/assets/library.png)

## What's new in 1.1

- One Mac app with its own windows. No browser tab is needed.
- A library of recordings with search, folders, trash, import and downloads.
- Summaries in a form you choose: short, full or action items.
- Several AI services, with a choice per recording.
- A first-start setup with a voice test.
- A progress bar while a recording is transcribed. You can record again in the meantime.
- One language per recording.
- OnCue asks "Is the call over?" when the other side has been quiet for a few minutes.
- Recordings can be named after the matching calendar item (off until you switch it on).
- Five screen languages: English, Dutch, and German, French and Spanish in beta.

All changes: [CHANGELOG.md](CHANGELOG.md).

## Install on a Mac, no technical knowledge needed

**What you need:** a Mac with an Apple chip (M1 or newer), macOS 14.2 or newer and at least 5 GB of free disk space.

### Route 1: download the app (.dmg)

1. Download `OnCue-<version>-arm64.dmg` from the [latest release page](https://github.com/Vinix24/OnCue/releases/latest). This is the official Mac app: signed with a Developer ID and notarised by Apple. An earlier signed build was installed from Finder and used on a clean MacBook Air on 18 December 2026.
2. Open the .dmg and drag **OnCue** to **Applications**.
3. Open **OnCue** from Applications. macOS asks for the microphone and for system audio: click Allow.
4. The speech model downloads the first time OnCue starts, so the first start takes a while. OnCue opens on your library: the list of recordings with a **Record** button. **Live coach** is a button in that same window.

The release has a `.sha256` file next to the .dmg, for people who want to check the download. The app keeps its data under `~/Library/Application Support/OnCue/`. On a first start OnCue measures how fast this Mac transcribes and picks the speech model from that (a smaller one on a slower Mac). On a very slow Mac the live transcript can lag. **Record** transcribes after the call and is the better choice there.

### Route 2: one line in Terminal

Prefer Terminal? The install downloads about 2.8 GB. On a fast connection that took 55 seconds in one measurement. On a normal home connection expect several minutes, up to about 15.

1. Press Cmd+Space, type `Terminal` and press Enter.
2. Paste this line and press Enter:

```bash
/bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Vinix24/OnCue/main/scripts/bootstrap.sh)"
```

3. Wait until it says `OnCue is installed.` Then open **OnCue** from Launchpad: it starts on your library of recordings.

If your Mac has no Apple developer tools yet, the first install can open an Apple window with an Install button and ask for your Mac password (you do not see it while typing). The Terminal tells you when that happens.

**Prefer to let an AI assistant do it?** Paste this in Claude Code, Codex or Cursor:

```text
Install OnCue on my Mac. First read https://raw.githubusercontent.com/Vinix24/OnCue/main/docs/INSTALL_WITH_AI.md and follow those steps exactly. Tell me if I have to click something or type my password.
```

**Windows:** experimental; the Mac is the main platform. You install it with the script `scripts/install.ps1`; there is no official signed app, and the installer build is not published yet. A live call with detection is not verified on Windows hardware yet. The steps are in [INSTALL.md](INSTALL.md#windows), in English.

**Nederlands:** Het scherm is standaard Engels, live gesprekken zijn standaard Nederlands. Zet `LANGUAGE=nl` in `.env` voor een Nederlands scherm (zie het [Nederlandse deel](#nederlands)). Je hebt een Mac met Apple-chip nodig, macOS 14.2 of nieuwer en 5 GB vrije ruimte. Open Terminal (Cmd+Spatie, typ `Terminal`, Enter), plak dezelfde regel als hierboven en wacht tot het klaar is. Of geef je AI-assistent de opdracht uit het [Nederlandse deel](#nederlands). Daar staat ook wat OnCue is, wat er op je computer blijft en hoe je het als notulist gebruikt.

---

## Nederlands

OnCue is een notulist en een gesprekscoach die op je eigen computer draaien. Het luistert mee met een videogesprek in Teams, Zoom, Meet of een ander programma. Wat er gezegd wordt, zet het om in tekst. Na afloop staat het hele gesprek in een bestand op je computer. Coaching tijdens het gesprek is een extra mogelijkheid, die je als notulist uit laat.

**Wat op je computer blijft.** In de standaardinstelling blijven geluid en tekst op je computer. Het omzetten van spraak naar tekst gebeurt op je eigen computer. Er is geen online AI-dienst aangesloten. De tekst van het gesprek gaat nergens heen. Het geluid zelf wordt niet bewaard, tenzij je dat aanzet. Zonder licentiesleutel maakt OnCue ook geen contact met de maker.

**Wat je zelf kunt aanzetten.** Een samenvatting met actiepunten vraagt om een taalmodel. Met een taalmodel op je eigen computer blijft de tekst daar. Met de cloudomgeving van je eigen organisatie of een openbare AI-dienst gaat de tekst van het gesprek wel naar buiten. Die keuze maak je per gesprek. Twee andere instellingen halen het geluid van die lokale route af. De eerste stuurt het geluid naar de dienst Groq voor snellere transcriptie. De tweede zet de transcriptieserver open voor andere computers in je netwerk, zonder versleuteling. Beide staan standaard uit.

![De OnCue-bibliotheek: een lijst met opnames met mappen, zoeken en een knop Opnemen](docs/assets/library-nl.png)

**Zo probeer je het als notulist.** Je hebt een Mac nodig met een Apple-chip (M1 of nieuwer), macOS 14.2 of nieuwer en minstens 5 GB vrije ruimte. Windows is experimenteel. Je installeert het met een script; er is geen officiële ondertekende app. De stappen staan in [INSTALL.md](INSTALL.md#windows), in het Engels.

**Route 1: de app downloaden (.dmg).** Dit is de officiële Mac-app. Hij is ondertekend met een Developer ID en door Apple genotariseerd. Op 18 december 2026 is een eerdere ondertekende build via Finder geïnstalleerd en gebruikt op een schone MacBook Air. Download `OnCue-<versie>-arm64.dmg` van de [nieuwste release](https://github.com/Vinix24/OnCue/releases/latest) (naast het .dmg staat een `.sha256`-bestand), open het bestand en sleep **OnCue** naar **Programma's**. Open OnCue, sta de microfoon en systeemaudio toe, en wacht: het spraakmodel wordt de eerste keer bij het starten gedownload. OnCue opent op de bibliotheek: je ziet de lijst met opnames en een **Opnemen**-knop. **Live coach** is een knop in datzelfde venster.

**Route 2: één regel in Terminal.** Er wordt ongeveer 2,8 GB gedownload. Op een snelle verbinding duurde het 55 seconden. Op een gewone thuisverbinding zijn het een paar minuten, tot ongeveer 15.

1. Open Terminal: druk op Cmd+Spatie, typ `Terminal` en druk op Enter. Plak deze regel en druk op Enter. Wacht tot er `OnCue is installed.` staat.

   ```bash
   /bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Vinix24/OnCue/main/scripts/bootstrap.sh)"
   ```

   Heeft je Mac nog geen ontwikkelhulpmiddelen van Apple, dan kan de eerste installatie een Apple-venster openen met een knop Installeer en om je Mac-wachtwoord vragen. Dat wachtwoord zie je niet terwijl je typt. Terminal meldt het als dat gebeurt.
2. Of laat je AI-assistent het doen met precies deze opdracht: `Installeer OnCue op mijn Mac. Lees eerst https://raw.githubusercontent.com/Vinix24/OnCue/main/docs/INSTALL_WITH_AI.md en volg die stappen precies. Zeg het me als ik iets moet aanklikken of mijn wachtwoord moet invullen.`
3. Open OnCue vanuit Launchpad. OnCue opent op de bibliotheek: je ziet de lijst met opnames en een **Opnemen**-knop. De eerste keer vraagt macOS toestemming voor de microfoon en voor systeemaudio. Klik op Sta toe.
4. Druk op **Opnemen** als het gesprek begint en op **Stop** als het klaar is. Daarna schrijft OnCue het gesprek uit naar `transcript.md`, met regels als `[00:12] Ik: ...` en `[00:15] Gesprekspartner: ...`. Je vindt de opname terug in de bibliotheek.

Vertel je gesprekspartners vooraf dat je het gesprek opneemt en laat uitwerken. Wil je ook een live dashboard met coaching? Klik dan op **Live coach** in het venster van de notulist. Live coaching is gratis en werkt zonder sleutel. Het coachscherm gaat dan open. Met **Start Call** op dat scherm begint een opname met coach. De knop **Transcriptie** zet de coach uit en brengt je terug naar de opnamepagina.

**Wat is nieuw in 1.1.** Eén Mac-app met eigen vensters. Een bibliotheek met zoeken, mappen, prullenbak, importeren en downloaden. Samenvattingen in een vorm die je kiest. Meer AI-diensten, met een keuze per opname. Een startinstelling met een stemtest. Zie [CHANGELOG.md](CHANGELOG.md).

**Nederlands instellen.** Nieuwe installaties hebben een Engels scherm; live transcriptie en detectie zijn al Nederlands. Zet in `.env` in de OnCue-map `LANGUAGE=nl` voor het scherm en start OnCue opnieuw. Een andere gesprekstaal kies je bij "Taal van je gesprekken" in de instellingen (in `.env`: `CALL_LANGUAGE=en` samen met `CALL_LANGUAGE_SOURCE=user`).

Een samenvatting erbij laten maken door een taalmodel: stel een AI-dienst in bij de instellingen en kies het tabblad Samenvatting bij de opname. De privacy-uitleg met de AVG staat in [docs/PRIVACY.md](docs/PRIVACY.md), in het Engels.

---

## Two ways to use it

| | Notetaker | Live copilot |
|---|---|---|
| How you start it | **Record** in the library (Dutch screen: **Opnemen**) | **Live coach** in the library, then **Start Call** on the coach screen |
| During the call | A timer and level meters: both sides are recorded | Live transcript, talk-time coaching and detection cards in the dashboard |
| After the call | After **Stop**, a readable `transcript.md` (`Ik` / `Gesprekspartner`, or `Me` / `Other` in English, with timestamps) in the session folder `data/sessions/<time>/` (the .dmg app: under `~/Library/Application Support/OnCue/`), with **Open transcript** and **Show in Finder** on the recorder page | A report with the transcript, detections and talk-time |
| Needs an LLM | No. The transcript never calls one. A summary, written from the recording's Summary tab, needs an AI service | No. An LLM adds summaries and live suggestions |

Both run in one app. OnCue opens on the library (search, folders, trash, import, downloads). From a checkout, `.venv/bin/oncue start` opens it. Switching Live coach on never restarts a recording.

Also in the notetaker:

- **Recording bar** (macOS): a floating bar with a global hotkey (default Control-Option-R, `BAR_HOTKEY`), record, stop, pause and markers. The .dmg app carries it.
- **Auto-stop:** a recording stops after 120 s of silence on both tracks (`RECORDER_AUTOSTOP_SILENCE_SECONDS`).
- **Echo filter:** without a headset, microphone lines that are the other side's loudspeaker are dropped from the transcript (`TRANSCRIPT_ECHO_FILTER`, default on).
- **Warnings:** if the system-audio tap is lost, OnCue warns, reattaches and logs it in the transcript.
- **Per-customer vocabulary:** hotwords for the speech model, checked by `scripts/render_vocabulary.py`.
- **Calendar names:** with "Use calendar for names" on, a recording is named after the matching calendar item.
- **AI services:** several services, each with its own key, set in the settings window; a recording can choose its own when it starts.
- **Phase gating:** in the first two minutes, low-confidence detections are dampened, and scheduling talk cannot produce buying signals.

## Install

macOS 14.2 or newer on an Apple chip (M1 or newer), at least 5 GB free. Windows: see [INSTALL.md](INSTALL.md#windows).

**One line, for everyone.** Paste it in Terminal:

```bash
/bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Vinix24/OnCue/main/scripts/bootstrap.sh)"
```

It checks your Mac, downloads OnCue into `~/OnCue`, installs it and puts `OnCue.app` in `~/Applications`. The line is safe to run again: it keeps your `.env` and `data/`. When a release carries prebuilt programs, it downloads those (about 2.8 GB in total, no compiler, no Homebrew, no password). Otherwise it builds from source: that installs Apple's command line tools and Homebrew, which opens an Apple window and asks for your password. The log is `~/Library/Logs/OnCue/install-<timestamp>.log`.

**Or let an AI assistant do it.** Paste this in Claude Code, Codex or Cursor:

```text
Install OnCue on my Mac. First read https://raw.githubusercontent.com/Vinix24/OnCue/main/docs/INSTALL_WITH_AI.md and follow those steps exactly. Tell me if I have to click something or type my password.
```

**For developers**, the manual route in a checkout (needs the Xcode command line tools and `cmake`; the installer adds Python 3.11 when it is missing):

```bash
xcode-select --install          # skip if already installed
brew install cmake
git clone https://github.com/Vinix24/OnCue.git
cd OnCue
bash scripts/install.sh         # .venv, dependencies, whisper.cpp and its model, .env with LLM_PROVIDER=none, OnCue.app
.venv/bin/oncue start   # starts OnCue on localhost:8760 and opens the library in the browser
```

Open `~/Applications/OnCue.app` (or Launchpad): it opens on your library; after **Stop** OnCue writes `transcript.md`. The **Live coach** button switches the coach on and opens the coach screen. **Transcription** on that screen switches the coach off and goes to the recorder page. No LLM key is needed for either. The dashboard is English by default (Dutch: `LANGUAGE=nl` in `.env`) and live calls are Dutch until you pick a call language in Settings. Other install paths and troubleshooting: [INSTALL.md](INSTALL.md). Every setting: [docs/CONFIG.md](docs/CONFIG.md).

---

## Notetaker

The library is the notetaker.

1. Open OnCue and click **Record**. macOS asks once for permission to record audio. Tell the other participants that you record the call ([consent](docs/PRIVACY.md#consent-for-recording)).
2. Click **Stop** when the conversation ends. OnCue transcribes the recording on your machine.
3. Open the recording in the library. It has a Transcript tab and a Summary tab, and downloads as text, Markdown, Word or audio.

Each recording is a folder in `data/sessions/<id>/`. A packaged app or a `pipx` install keeps it under `~/Library/Application Support/OnCue/`. Speakers are split by audio channel, not by person: `Me` is your microphone and `Other` is everything you hear through the computer (`Ik` and `Gesprekspartner` on a Dutch screen). For one label per person, run `scripts/post_process_call.py` on the WAV with several voices afterwards ([docs/DIARIZATION.md](docs/DIARIZATION.md)). The audio is kept unless you set `NOTETAKER_KEEP_AUDIO=false`.

A summary needs an AI service, set in the settings window. With none set, no transcript text is sent anywhere. With a local model the text stays on your machine; with your own cloud tenant or a public provider it goes there.

---

---

## Live copilot

The coaching route: a live transcript, talk-time coaching in the dashboard, and pain points, objections and buying signals as they come up. Detection runs through `semantic-router`, an embedding classifier that stays local, so it works without an LLM.

1. In the library, click **Live coach**. The coach screen opens. While the coach is on, **Open coach screen** in the app menu leads back to it.
2. Under **Modules**, check that **Talk Time**, **Live Transcript** and **AI detection** (Dutch UI: *AI detectie*) are on. The `discovery`, `coaching_only` and `notetaker` presets leave detection off on purpose.
3. Click **Start Call**. It starts a recording with the coach, or joins the running one.

With an LLM provider set, OnCue also uses it for window classification, a rolling summary, live suggestions and the post-call report. Choosing one: [INSTALL.md](INSTALL.md#choosing-an-llm-provider). Detection profiles for other conversation types: [docs/PRESETS.md](docs/PRESETS.md).

### Demo

![OnCue live demo](docs/assets/demo/demo.gif)

A scripted discovery call playing through the coaching dashboard: live transcript, pain points firing, a monologue coaching alert with the talk-time split, a price objection, and a buying signal. The counter-response suggestion in the recording is Pro (`coaching.response_playbook`); a free install shows a locked teaser there.

| Talk-time coaching | Objection detected |
|---|---|
| ![Talk-time coaching alert and talk-time split](docs/assets/demo/screenshot-dashboard.png) | ![Objection card with counter-response suggestion](docs/assets/demo/screenshot-objection.png) |

---

## Privacy

Privacy is the default, not an option you opt into. Audio capture, transcription, and pain-point detection run on your machine by default. No LLM is configured by default. Transcript text only leaves the machine if you explicitly configure an LLM destination, and that choice is made per conversation, not locked in at install time.

| Where LLM text goes | What it means | When to use it |
|---|---|---|
| **No LLM (default)** | `LLM_PROVIDER=none`. The live cues (embedding-based detection and talk-time coaching) run fully local. No transcript text is sent anywhere. | Default. Sensitive or regulated calls. |
| **Local LLM of your choice** | For example `LLM_PROVIDER=ollama` with a model you run yourself. The text stays on the machine. | Calls where you want LLM-backed features without any outbound text. |
| **Own cloud tenant** | Your own Azure OpenAI subscription or Vertex AI project. The text stays inside a cloud boundary your organization already governs. | Regulated B2B where a new processor is a procurement blocker. |
| **Public provider with your own key** | OpenRouter (`LLM_PROVIDER=openrouter`): one key gives access to many models. | Internal meetings, sales training, or any call where the sensitivity allows it. |

**Text.** With an LLM configured, what is sent depends on the task: a sliding window of prospect speech for detection, a rolling summary input (every 60 seconds, up to 40 lines with speaker labels), live suggestions with your uploaded context documents, and the whole transcript for the post-call report. All of it passes one PII seam first. By default (`PII_REDACTION=cloud_only`) that seam redacts only before public providers: a local model and your own tenant get the raw text. The redaction is pattern based (no name recognition beyond a fixed list of Dutch first names), so it is a safety net and not a guarantee. The first three tasks run inside detection, which the notetaker preset switches off. A recording without the Live coach therefore sends text only when a summary or report is made: the whole transcript, after the call.

**Audio.** By default audio never touches a network call. One opt-in route sends audio off the machine: `WHISPER_BACKEND=groq` uploads every audio chunk to Groq. Binding the whisper.cpp server to a non-loopback `WHISPER_CPP_SERVER_HOST` is not local either: it opens an unencrypted listener on your network. Neither is on by default and no PII filter runs on audio. In the coaching route a client's privacy ceiling refuses both. The notetaker has no client choice and no ceiling check: by default it transcribes the recorded files on your machine, and with `WHISPER_BACKEND=groq` it uploads the recorded tracks to Groq as well.

**No calls to the maker.** Without a license key, the open source version makes no call to the maker: no license check, no central audit, and the measurement signals are off.

No LLM key or model ships with OnCue. Per task, the limits of the redaction, AVG/GDPR and the AI Act: [docs/PRIVACY.md](docs/PRIVACY.md). The invariants CI checks on every PR: [docs/ARCHITECTURE_BOUNDARIES.md](docs/ARCHITECTURE_BOUNDARIES.md).

---

## How it works

```
Audio (mic + system) ─┬─▶ Transcription (whisper.cpp, local) ─┬─▶ Live transcript in the dashboard
                      │                                        ├─▶ Post-call report file
                      │                                        └─▶ Detection (semantic-router) ─▶ Coaching dashboard
                      └─▶ VAD (talk-time) ──────────────────────────────────────────────────────▶ Coaching dashboard
```

The notetaker records both sides and transcribes them after the call. The live copilot adds detection and talk-time. All components talk over WebSocket on `localhost:8760`, and every module runs and tests on its own. Full breakdown: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Platform support

**macOS** is the primary platform. AudioTee's whole-system audio tap is the default capture path, with no virtual audio device needed. **Windows** is experimental. It captures through WASAPI loopback and, with `WINDOWS_ENDPOINT_FOLLOW=true`, follows the output device where the call plays (ADR-008). A live call with detection is not verified on Windows hardware yet. Setup and current limits: [INSTALL.md](INSTALL.md#windows) and [KNOWN_ISSUES.md](KNOWN_ISSUES.md).

## Documentation

| Document | Covers |
|---|---|
| [INSTALL.md](INSTALL.md) | Install paths, LLM providers, Windows, troubleshooting |
| [docs/PRIVACY.md](docs/PRIVACY.md) | What leaves the machine per task, PII redaction, AVG/GDPR and the AI Act |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | Full architecture: data plane, BYO-tenant boundary, component diagram |
| [docs/ARCHITECTURE_BOUNDARIES.md](docs/ARCHITECTURE_BOUNDARIES.md) | The invariants CI enforces (local-first, provider-agnostic, localhost-only, ...) |
| [docs/CONFIG.md](docs/CONFIG.md) | Full `.env` configuration reference |
| [docs/PRESETS.md](docs/PRESETS.md) | Module presets and detection profiles per conversation type |
| [docs/USE_CASES.md](docs/USE_CASES.md) | Conversation types and their legal context |
| [docs/FEATURES.md](docs/FEATURES.md) | Free vs. Pro feature matrix |
| [docs/BENCHMARKS.md](docs/BENCHMARKS.md) | Local latency per pipeline stage, suggestion latency (OpenRouter against Vertex) and free-tier live detection, measured on real hardware |
| [docs/FAQ.md](docs/FAQ.md) | Common setup and usage questions |
| [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md) | Diagnosing setup problems |
| [docs/INDEX.md](docs/INDEX.md) | Full documentation index |

## Testing

```bash
source .venv/bin/activate
python -m pytest tests/
```

CI runs the full suite on every PR (see the badge at the top of this file).

---

## License

The core is licensed under **AGPL-3.0** ([LICENSE](LICENSE)): anyone who distributes a modified version or runs it as a network service must publish their modifications under the same license. A [commercial license](LICENSE-COMMERCIAL.md) is available for organizations that cannot operate under AGPL terms. Pro and Enterprise features are proprietary extensions distributed separately under that commercial license; the free, self-hosted core in this repo is complete and fully functional on its own. Third-party attribution: [THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md).

Building an integration inside OnCue that you want to keep closed, resell or embed in your own product? That needs a [commercial licence](LICENSE-COMMERCIAL.md). Integrations through the MCP bridge or the exports are free. Want to deploy OnCue for your clients? [Become a partner](LICENSE-COMMERCIAL.md).

## Contributing

Pull requests are welcome. Read [CONTRIBUTING.md](CONTRIBUTING.md) first. Contributors agree to [CLA.md](CLA.md); community conduct is governed by [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md). For security disclosures, follow [SECURITY.md](SECURITY.md) instead of opening a public issue.

## Links

- Website: [oncueassistant.com](https://oncueassistant.com)
- Issues: [GitHub Issues](https://github.com/Vinix24/OnCue/issues)
- Contact: info@vincentvandeth.nl
