# OnCue source launchers

## Start

Open `Start OnCue.app` from Finder or the Dock, double-click `start-oncue.command`,
or run:

```bash
bash scripts/launcher/oncue-launch.sh
```

Both starters delegate to `oncue-launch.sh`. It starts `python -m oncue` without
mode arguments and opens the library at `http://127.0.0.1:8760/` (or `WS_HUB_PORT`
from `.env`). Choose note-taking or Live coach inside the app. There is no mode
question, speed-based routing, or separate dashboard/presentation tab at startup.
The old `dashboard` and `record` arguments and `ONCUE_LIVE_ANYWAY` launcher override
have been removed. Speed-check settings still apply inside the app.

If this install already owns the configured port, the launcher opens its library
without restarting the server or interrupting a recording. A listener from another
folder or with unknown ownership blocks startup with an error. The server's existing
instance lock prevents a second server from starting concurrently.

The server manages the recording bar (`bin/OnCue Bar.app`) and its lifetime.
`BAR_HOTKEY` in `.env` still selects the hotkey; the bar's default is `ctrl+option+r`.
The bar log is `data/logs/launcher-bar.log`. A missing bar does not stop the server.

These instructions cover launchers built from this checkout (macOS source and tarball
installs, where the browser is the window). The installed Mac app is its own shell: it opens
the library in its own window, starts the server itself and has its own login setting
(**Settings > Appearance > Open OnCue at login**). The Windows starter has its own flow.
The signed and notarised .dmg on a clean Mac and a physical Windows run are not yet
accepted.

## Repository and diagnostic options

The app can live outside the repository. It uses `ONCUE_REPO` when set, then the
repository next to the launcher, then the path saved in `~/.oncue/repo-path`.
If no install is found, the folder picker asks for the project folder and remembers it.
An invalid explicit `ONCUE_REPO` fails instead of selecting another install.

`LANGUAGE` in `.env` selects the install/startup message language through
`oncue-language.sh`. `ONCUE_LAUNCH_DRY_RUN=1` prints `REPO_ROOT` and `PORT` without
starting processes or opening a browser. `ONCUE_PID_DIR` overrides the PID directory
(default `/tmp`); the server PID file is `oncue-launcher-server.pid`.
The launcher uses `ONCUE_NO_BROWSER=1` for the server so it opens the library only once.

## Stop

Run `scripts/launcher/stop-oncue.command`. It checks `/status`, asks before finishing
an active recording, and sends SIGTERM to the server. It waits up to 60 seconds and
never escalates to SIGKILL. The server stops its recording bar during shutdown.

## Server ports

| Port | Service |
|------|---------|
| 8760 | Library, note-taking, Live coach, API and WebSocket (one server) |

8760 is the only OnCue port (`WS_HUB_PORT`); earlier versions ran a second server for note-taking on its own port.

## Rebuild the Dock app and icon

```bash
python3 scripts/launcher/icon/generate_icon.py
bash scripts/launcher/build_app.sh
```

The icon generator requires Pillow and macOS `iconutil`. It creates the master PNG,
iconset and `.icns` from the same geometry as the dashboard and presentation SVGs.
The icon is a white ring and baton ending in a red cue dot on a dark tile.

| File | Purpose |
|------|---------|
| `icon/icon_1024.png` | Master PNG; open with Quick Look to inspect |
| `icon/sales-copilot.iconset/` | Icon sizes from 16 to 512 pixels |
| `icon/sales-copilot.icns` | macOS icon bundle |
| `icon/generate_icon.py` | Reproducible icon generator |
| `../../dashboard/assets/oncue-mark.svg` | Dashboard mark and favicon |
| `../../presentation/assets/oncue-mark.svg` | Presentation mark |

`build_app.sh` rebuilds `Start OnCue.app`, sets its bundle name to OnCue, copies the
icon and signs the bundle locally. Without an icon it builds with the default
applet icon and prints a warning. It also removes a stale `Start Sales Copilot.app`.
Drag `Start OnCue.app` from this folder to the Dock. If Finder caches the old icon,
remove the Dock shortcut and add it again.

## Troubleshooting

Allow microphone access in **System Settings → Privacy & Security → Microphone**
for the launcher (`applet`) or Terminal, depending on how OnCue was started.
Rebuilding signs the app again and can require granting system-audio permission
again in **Privacy & Security → Screen & System Audio Recording**.

For startup errors, inspect `data/logs/launcher-server.log`. Reopening the launcher
reuses a running server; use the stop command before an intentional restart.
If the virtual environment is missing, run `bash scripts/install.sh` in the checkout.
See [INSTALL.md](../../INSTALL.md) for installation details.
