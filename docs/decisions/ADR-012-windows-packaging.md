# ADR-012: Windows packaging, runtime, data and updates

Status: Accepted.

Date: 2026-12-06

## Context

The Windows PowerShell installer needs a checkout and an existing Python installation. End users need one per-user installer that works with a standard account. This record fixes the packaging contract before the Windows installer is built, following [ADR-006](ADR-006-macos-dmg-packaging.md) where Windows allows.

Code references below are `file:line` on `main` at `ca9895a6b729f8c7493ea9da82719e5161a88375`. They describe the existing seams; the Windows starter, installer and CI jobs decided here are subsequent implementation work.

## Decision

1. **Payload: embedded Python 3.12 x64, the notetaker install set and whisper.cpp.**
   - Inno Setup installs per user with `PrivilegesRequired=lowest`. CI builds the OnCue wheel and stages it and dependency wheels with `pip install --target`, using `constraints.txt`. The single install set is `oncue[windows]` plus `aiosqlite>=0.20`, including their transitive dependencies. The `windows` extra supplies `httpx`; `aiosqlite` supplies post-call report persistence (`pyproject.toml:24`, `pyproject.toml:150`, `pyproject.toml:193`, `src/oncue/modules/reports/session.py:14`). This matches the `notetaker` profile in `scripts/install.ps1:120`.
   - No `detector` extra or Live coach detection dependencies; no additional extras. The full profile remains a separate developer choice (`scripts/install.ps1:125`). The starter opens the existing one-server notetaker page (`src/oncue/__main__.py:787`).
   - Ship whisper.cpp **v1.9.1**, asset `whisper-bin-x64.zip`, SHA-256 `7d8be46ecd31828e1eb7a2ecdd0d6b314feafd82163038ab6092594b0a063539`, with its CLI, server and companion DLLs (`scripts/install.ps1:89`). No compiler, system Python or pip run is required on the user's machine. Dependencies are vendored at build time, as recommended for [embedded Python](https://docs.python.org/3.12/using/windows.html#the-embeddable-package).

2. **Native prerequisites: app-local MSVC runtime, without elevation.**
   - Include the x64 `vcruntime140.dll`, `vcruntime140_1.dll` and `msvcp140.dll` needed by the embedded Python/native payload and whisper.cpp, the exact runtime set already checked in `scripts/install.ps1:816`. Place the runtime beside the embedded Python executable and beside the whisper executables inside the install folder; retain native libraries supplied by the wheels and whisper archive.
   - Obtain redistributable DLLs from the Microsoft runtime distribution, pin them in the build manifest, and inspect native imports during packaging: an unresolved non-system DLL fails the build. Windows 11 supplies the Universal CRT. Do not run `vc_redist.x64.exe`, write System32 or depend on a globally installed MSVC redistributable. [Microsoft's local deployment route](https://learn.microsoft.com/en-us/cpp/windows/choosing-a-deployment-method?view=msvc-170) permits this; it removes the administrator prerequisite currently warned about in `scripts/install.ps1:819`.

3. **Writable data and the first `.env`: owned by the starter.**
   - Use `resolve_app_support()`: normally `%LOCALAPPDATA%\OnCue`, with the existing Windows fallback and legacy-folder selection preserved (`src/oncue/core/paths.py:107`, `src/oncue/core/paths.py:208`, `src/oncue/core/paths.py:301`). The install folder defaults to `%LOCALAPPDATA%\Programs\OnCue`. Settings, models, logs and recordings belong in user data, so updates and uninstall cannot remove them.
   - Before starting the server, the starter creates the data tree, seeds resource defaults and creates `.env` **only if absent**, from the shipped `.env.example`. The payload must explicitly include that template: the wheel resource list currently omits it (`pyproject.toml:273`). Reuse the env writer's quoting and serialized writes; make its paths and `load_env()` use the packaged data/resource resolvers independently of the working directory (`src/oncue/core/env_writer.py:29`, `src/oncue/core/env_writer.py:41`, `src/oncue/core/config.py:57`).
   - Seed `WHISPER_BACKEND=whisper.cpp` and `WHISPER_MODEL=large-v3-turbo-q8_0`; these are identifiers, not paths. Set `WHISPER_CPP_BINARY` and `WHISPER_CPP_SERVER_BINARY` to absolute paths to the installed `whisper-cli.exe` and `whisper-server.exe`. Set `WHISPER_CPP_MODEL_PATH` to the absolute user-data model path in point 4. Keep `WHISPER_MODEL_SOURCE=installer`, `LLM_PROVIDER=none`, automatic WASAPI selection through empty `AUDIO_CAPTURE_METHOD`, and the existing CPU thread rule (`.env.example:325`, `scripts/install.ps1:1138`). These are the fields read by `src/oncue/core/config.py:174` and `src/oncue/core/config.py:279`.
   - Keep `.env` across upgrades. Record the last starter-managed binary values and install root in user-data metadata. If the root changes, rewrite only `WHISPER_CPP_BINARY` and `WHISPER_CPP_SERVER_BINARY` whose values still exactly match those previous managed defaults. Never overwrite user-selected binaries, backend, model, credentials or other settings; a missing file alone is not proof of ownership. Missing or invalid metadata leaves values unchanged and reports the stale path. The model path stays in user data.

4. **Speech model: the Windows CPU choice, downloaded at first start.**
   - Use `large-v3-turbo-q8_0`, file `ggml-large-v3-turbo-q8_0.bin`, **874,188,075 bytes**, SHA-256 `317eb69c11673c9de1e1f0d459b253999804ec71ac4c23c17ecf5fbe24e259a1`. Fetch from the existing model source at revision `5359861c739e955e79d9a303bcbc70fb988958b1` (`scripts/install.ps1:97`). Destination: `resolve_app_support()/models/ggml-large-v3-turbo-q8_0.bin`, never the install folder. This preserves the CPU choice and avoids downloading the model with every app update.
   - Extend `src/oncue/core/model_download.py:23` from its hard-coded 1.6 GB macOS model to a per-platform model spec: identifier, filename, URL, byte length and SHA-256. Keep the current macOS spec. Replace the frozen-only destination check at `src/oncue/core/model_download.py:39` with a packaged-app check that also recognizes a validated packaging manifest beside the embedded executable. Do not set `sys.frozen` on Windows: its resource resolver assumes a macOS bundle (`src/oncue/core/paths.py:59`). Apply the same packaged check to model resolution in `src/oncue/core/config.py:174`.
   - The starter supplies `ModelDownloader` to the existing server and wizard, following `scripts/launcher/mac_app_main.py:100` and `src/oncue/server/main.py:27`. Reuse progress, resumable `.part` downloads, checksum validation and visible retryable failures (`src/oncue/core/model_download.py:102`, `src/oncue/core/model_download.py:203`). Record model spec, verification result and failure in the local log; never announce readiness without a verified complete model.

5. **Build source and release route: this repository's CI, from `main`.**
   - Define `.github/workflows/release-windows.yml` with a `build-windows` job that records an immutable commit from `main`, makes its public export and builds only that export. This reuses the source boundary in `scripts/build_dmg.sh:150`; a private checkout must not enter the payload. Keep the corresponding public source with the release, as ADR-006 requires.
   - `build-windows` produces `OnCue-<version>-x64.exe` and its `.sha256`, version from `pyproject.toml:3`, and retains them as CI artifacts. A separate `smoke-windows` job installs that artifact on a clean Windows runner, starts its embedded runtime and polls `/api/status` with a timeout. Require HTTP 200 and JSON with `state` exactly `waiting_for_config` or `idle`; record the launched process and version, and fail on missing, malformed or unknown evidence (`src/oncue/websocket/hub_api.py:55`, `src/oncue/websocket/hub_core.py:206`).
   - The future **`publish-windows` job in `release-windows.yml`** publishes the tested installer and checksum to the same public GitHub release as the tarball and `.dmg`, after the release tag matches the built source and acceptance evidence is recorded. Reuse the destination and tag route in `scripts/release_dmg.sh:13` and `scripts/release_dmg.sh:60`, not a separate download service. Today that script prints an operator upload command; `.github/workflows/release-macos-binaries.yml:21` publishes helper binaries, not the `.dmg`. Windows CI publishing is a new responsibility, not an existing macOS job.

6. **Stable identity, upgrade in place and separate checkout data.**
   - Fix Inno Setup `AppId` to `{F51CE63E-9381-4ED8-82A1-45C29C8DB279}` for every version. Reuse the registered per-user install location and Apps entry; an upgrade replaces app files in place after the running app exits. If the location changes, point 3 repairs managed paths. A stable identity avoids duplicate installs; this is the Windows counterpart of ADR-006 point 10.
   - Uninstall through Windows Apps removes installer-owned app files, shortcuts and installer registration, using Inno's uninstall log. Preserve any user files in the install folder and keep the entire user-data directory, including `.env`, downloaded models and recordings. This follows the writable/resource split in `src/oncue/core/paths.py:301` and `src/oncue/core/paths.py:334`.
   - A prior `install.ps1` checkout and its separate `.venv` can coexist. The installer neither edits nor migrates that checkout. **Data is not shared**: the script installs editable and keeps `.env`, downloads and recordings under its checkout; the packaged wheel resolves user data (`scripts/install.ps1:112`, `scripts/install.ps1:143`, `src/oncue/core/paths.py:77`). Moving recordings is an explicit user action, as in ADR-006. The existing server/port guards prevent starting over an active instance (`src/oncue/server/main.py:51`); coexistence does not imply two servers on the same port.

7. **Unsigned until the first business Windows customer.**
   - Accept SmartScreen's **unknown publisher** warning in this phase. Authenticode signing is outside this installer delivery; the first business Windows customer triggers a separate signing decision and certificate setup. Unlike the macOS notarization gate (`scripts/release_dmg.sh:41`), Windows publication does not require a signature yet. Checksum verification and the functional acceptance gate still apply.

8. **Acceptance: CI smoke plus a real standard-account Windows 11 run.**
   - Part A is complete only after a manual test on a clean Windows 11 laptop under a standard account: download with **Norton or Avast active**, install without administrator rights, complete the wizard **including the voice test**, make a short two-sided recording and verify both sides and its transcript, restart, upgrade, and uninstall through Apps. Verify settings and recordings survive restart/upgrade and user data survives uninstall. Exercise the wizard and recording behavior exposed by `src/oncue/server/app.py:89` and `src/oncue/server/lifecycle.py:120`.
   - Record antivirus warnings and SmartScreen prompts with the test result. Their presence or absence is **not a pass condition**; every functional step must pass. The automated `/api/status` smoke cannot prove audio capture, the wizard or uninstall on physical hardware and cannot substitute for this run.

## Payload assembly (WI-1)

Run `python scripts/windows/build_payload.py` with a full Windows x64 CPython installation
matching the embedded runtime's minor version and with pip installed. The builder reads all
download versions, URLs and SHA-256 digests from `packaging/windows/runtime.json`; Python
dependencies use the existing `constraints.txt`. It builds this checkout's wheel in the same
run and installs the decision's two requirements with their transitive binary wheels.
The public export explicitly includes and requires the runtime manifest.

The default output is `build/windows-payload` (already ignored by git); `--output` selects
another new directory. Existing outputs are refused. Build inputs remain in a sibling
`windows-work-*` directory for inspection, including after failure. The payload has Python
at its root, packages under `site-packages`, whisper executables under `whisper`, and
`.env.example` in `site-packages/oncue/_resources`. It contains no speech model.
After the import smoke, the builder atomically writes `oncue-package.json` beside
`python.exe`, with integer `schema_version: 1` and a nonempty string `app_version`
read from the installed OnCue wheel's metadata. `is_packaged_app()` accepts this
manifest or the existing frozen macOS marker; absent, unreadable, malformed or
unsupported manifests return false. This check selects user-data model paths in
the downloader and config without changing resource resolution or setting `sys.frozen`.

MSVC DLLs come from Microsoft's Visual Studio CRT and MFC redistributable VSIX archives, extracted without
executing an installer. Native imports also require `vcomp140.dll` (whisper),
`vcruntime140_threads.dll` and `msvcp140_atomic_wait.dll` (Torch); these accompany the
three CRT DLLs from point 2. PyWin32 also needs `mfc140u.dll`; a payload-local
`sitecustomize.py` processes dependency `.pth` files so PyWin32's native modules are on
the import path. A checksum-verified pefile wheel is used only as a build tool.
Every payload EXE, DLL and PYD is checked for normal and delay-load imports against payload
filenames and an explicit Windows system DLL/API-set allowlist. Missing libraries or
unreadable PE tables fail the build; the runner's installed redistributables cannot satisfy
the check. The builder then runs the embedded `import oncue, aiosqlite` smoke with
`PYTHONPATH` and `PYTHONHOME` removed and reports total size and the three largest installed
packages, including their wheel libraries. Windows execution and clean-machine acceptance
remain the subsequent CI and installer gates; an offline import-table test does not
establish that acceptance.

### Building the installer (WI-3)

Run `python scripts/windows/build_installer.py` after payload assembly, with Inno Setup
6.3+ (`iscc`) on PATH, or select its executable with `--iscc`. `--payload` defaults to
`build/windows-payload`; its versioned `oncue-package.json` must match `pyproject.toml`.
The installer copies the entire payload, including its starter, and writes
`OnCue-<version>-x64.exe` and `.exe.sha256` under `build/windows-installer` (`--output`
selects another directory). An existing installer is refused. On any OS, `--check`
validates inputs and prints the exact Windows compiler command without building.
The per-user installer creates shortcuts, reuses the registered install location and
asks to close applications using its `*.exe`, `*.dll` and `*.pyd` files before upgrading.
Shortcuts and post-install launch pass `-B` to embedded Python, disabling bytecode writes before startup hooks and app imports.
Uninstall uses Inno's uninstall log to remove installed files, shortcuts and registration;
user-added files in the install folder and the entire user-data directory are retained.

## Windows starter (WI-2b)

The payload includes `oncue_launcher.pyw` beside `pythonw.exe`. It creates the user-data
tree, seeds bundled defaults and prepares `.env` before handing a `ModelDownloader` to
the one server and its wizard. The speed check follows the download; the server page opens as its own Microsoft Edge app window
(`msedge.exe --app=<url>`, found through the App Paths registry entry or the standard install
folders), or in the default browser when Edge is not found or does not start. No recording bar is started on Windows.

`windows-launcher.json` in user data records schema version 1, the install root and the
managed binary values. Root changes repair only values still matching that record;
custom settings survive. Missing, unreadable or invalid metadata preserves `.env` and
logs the possibly stale binary paths. The starter serializes launches with a file lock
and holds the env writer's reentrant lock through ownership checks and atomic writes.
`load_env()` and the env writer recognize the packaging manifest independently of the cwd.
Console output and startup errors go to `data/logs/windows-launcher.log` in user data.
A refused start or occupied port produces a plain Windows message box and exit code 1.

`ONCUE_SKIP_MODEL_DOWNLOAD=1` makes `ModelDownloader.ensure()` start no download; only the `windows-installer` CI job sets it, so its install, start and uninstall check never fetches the speech model.

## Consequences

- End users need no developer tools or administrator account. The payload omits Live coach detection and the speech-model download is deferred to first start.
- Payload assembly, model selection, the starter and installer are implemented; CI jobs and acceptance gates remain required before this installer can ship.
- OnCue owns updates to its app-local runtime DLLs. Unsigned distribution may show warnings until the business-customer signing trigger is reached.
- Settings, models and recordings survive reinstall; switching from a PowerShell checkout does not silently merge data. Automatic update checks remain excluded, following ADR-006 point 7.
- Packaging, platform selection, path repair, checksums and release gates are deterministic rules. No LLM is needed for them. The existing local speech model remains necessary for transcribing open spoken language; packaging introduces no model-based decisions.
