#!/bin/bash
# Signed feasibility gate for the Mac app shell (app-schil.md, A2 "First step").
#
#   shell_attribution_probe.sh <OnCue.app | OnCue-*.dmg> <out_dir>   build and verify the probe bundle
#   shell_attribution_probe.sh --capture <out_dir>/OnCue.app          operator only: launch and capture
#
# Build: copies a signed OnCue.app (a --local-test build of this branch, or a .dmg), builds the shell
# from native/oncue-bar, makes it Contents/MacOS/OnCue with the Python entry as OnCue-runtime, sets
# ONCUE_SHELL_MODE=1 in the bundle's LSEnvironment (so a Finder or Dock relaunch is the shell too),
# signs runtime and shell with ONCUE_CERT_ID under the hardened runtime and verifies.
# It never launches anything: the capture raises macOS permission prompts only the operator answers.
#
# Capture: opens the probe bundle, waits for run/server.json, checks that the server's parent is
# the shell, and asks the runtime for the five-second voice test (microphone plus the system-audio tap).
# The capture needs the shell host (A2 part 2: --shell starts OnCue-runtime as its child); until that
# lands the build half runs, and --capture stops at "no server.json".
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd -P)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd -P)"
die() { echo "ERROR: $*" >&2; exit 1; }

if [[ "${1:-}" == "--capture" ]]; then
    APP="${2:-}"
    [[ -x "$APP/Contents/MacOS/OnCue" && -x "$APP/Contents/MacOS/OnCue-runtime" ]] || die "$APP is not a probe bundle"
    ENDPOINT="$HOME/Library/Application Support/OnCue/run/server.json"
    open "$APP"
    for _ in $(seq 1 240); do
        PORT="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["port"])' "$ENDPOINT" 2>/dev/null || true)"
        [[ -n "$PORT" ]] && break
        sleep 0.5
    done
    [[ -n "$PORT" ]] || die "no $ENDPOINT after 120 s: the runtime did not start under the shell"
    PID="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["pid"])' "$ENDPOINT")"
    PARENT="$(ps -o comm= -p "$(ps -o ppid= -p "$PID" | tr -d ' ')")"
    echo "runtime pid $PID on port $PORT, parent: $PARENT"
    [[ "$PARENT" == *"/Contents/MacOS/OnCue" ]] || die "the runtime is not a child of the shell"
    curl -sS --max-time 30 -X POST "http://127.0.0.1:$PORT/api/first-start/voice-test/record"
    echo
    exit 0
fi

SRC="${1:-}"; OUT="${2:-}"
[[ -n "$SRC" && -n "$OUT" ]] || die "usage: $0 <OnCue.app | OnCue-*.dmg> <out_dir>  |  $0 --capture <probe OnCue.app>"
[[ "$(uname -s)" == "Darwin" && "$(uname -m)" == "arm64" ]] || die "this probe needs an Apple Silicon Mac"
CERT_ID="${ONCUE_CERT_ID:-${SALES_COPILOT_CERT_ID:-}}"
[[ -n "${ONCUE_CERT_ID:-}" || -z "$CERT_ID" ]] || echo "SALES_COPILOT_CERT_ID is deprecated; use ONCUE_CERT_ID" >&2
[[ -n "$CERT_ID" ]] || die "set ONCUE_CERT_ID to a Developer ID Application identity; attribution is only meaningful signed"
[[ ! -e "$OUT/OnCue.app" ]] || die "$OUT/OnCue.app exists; pass an empty out_dir"
mkdir -p "$OUT"
APP="$OUT/OnCue.app"

if [[ "$SRC" == *.dmg ]]; then
    MNT="$(mktemp -d "${TMPDIR:-/tmp}/oncue-probe-mnt.XXXXXX")"
    hdiutil attach -nobrowse -readonly -mountpoint "$MNT" "$SRC" >/dev/null
    ditto "$MNT/OnCue.app" "$APP" || { hdiutil detach "$MNT" >/dev/null; die "no OnCue.app in $SRC"; }
    hdiutil detach "$MNT" >/dev/null
else
    [[ -d "$SRC/Contents/MacOS" ]] || die "$SRC is not an app bundle"
    ditto "$SRC" "$APP"
fi
MACOS="$APP/Contents/MacOS"
[[ -x "$MACOS/OnCue" ]] || die "$APP has no Contents/MacOS/OnCue"
[[ ! -e "$MACOS/OnCue-runtime" ]] || die "$APP already has a shell; start from a plain OnCue.app"

echo "=== Building the shell ==="
swift build -c release --package-path "$REPO_ROOT/native/oncue-bar" --product OnCueBar
SHELL_BIN="$(swift build -c release --package-path "$REPO_ROOT/native/oncue-bar" --show-bin-path)/OnCueBar"
[[ -x "$SHELL_BIN" ]] || die "no shell binary at $SHELL_BIN"

echo "=== Assembling: shell as Contents/MacOS/OnCue, Python entry as OnCue-runtime ==="
mv "$MACOS/OnCue" "$MACOS/OnCue-runtime"
cp "$SHELL_BIN" "$MACOS/OnCue"
chmod 755 "$MACOS/OnCue"
python3 - "$APP/Contents/Info.plist" <<'EOF'
import os, plistlib, sys
path = sys.argv[1]
with open(path, "rb") as f:
    info = plistlib.load(f)
info.setdefault("LSEnvironment", {})["ONCUE_SHELL_MODE"] = "1"
with open(path + ".tmp", "wb") as f:
    plistlib.dump(info, f)
os.replace(path + ".tmp", path)
EOF

echo "=== Signing (hardened runtime, Developer ID) ==="
codesign --force --options runtime --timestamp --sign "$CERT_ID" \
    --entitlements "$REPO_ROOT/scripts/oncue.entitlements" "$MACOS/OnCue-runtime"
codesign --force --options runtime --timestamp --sign "$CERT_ID" \
    --entitlements "$REPO_ROOT/scripts/oncue-shell.entitlements" "$APP"

echo "=== Verifying ==="
codesign --verify --deep --strict --verbose=2 "$APP"
# Captured first: grep -q closing the pipe early would fail the pipeline under pipefail.
ENTITLEMENTS="$(codesign -d --entitlements - --xml "$MACOS/OnCue" 2>/dev/null)"
[[ "$ENTITLEMENTS" == *"com.apple.security.device.audio-input"* ]] || die "the shell lacks the audio-input entitlement"
for exe in "$MACOS/OnCue" "$MACOS/OnCue-runtime"; do
    DETAILS="$(codesign -dv "$exe" 2>&1)"
    [[ "$DETAILS" == *"(runtime)"* && "$DETAILS" == *"TeamIdentifier="[A-Z0-9]* ]] || die "$exe is not Developer-ID signed with the hardened runtime"
done
spctl --assess --type execute -vv "$APP" 2>&1 || echo "NOTE: spctl rejects the unnotarized probe bundle; expected for a local test"

cat <<EOF

=== Probe bundle ready: $APP ===
Operator checks (macOS will ask for permission; answer the prompts yourself):
  1. bash scripts/shell_attribution_probe.sh --capture "$APP"
     Expect ONE microphone prompt and ONE system-audio prompt, both naming OnCue.
  2. Quit OnCue, then run the same command again.
     Expect NO new prompt.
  3. Open System Settings > Privacy & Security > Microphone, and > Screen & System Audio Recording.
     Expect OnCue listed (not Python, not OnCue-runtime).
All three must hold before A3, A4a or A4b start. If the grant lands on the runtime, capture moves into the shell.
EOF
