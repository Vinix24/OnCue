#!/bin/bash
# Build OnCue.app and OnCue-<version>-arm64.dmg from the PUBLIC export (ADR-006).
#
# Usage:
#   bash scripts/build_dmg.sh [--source DIR] [--binaries DIR] [--out DIR]
#                             [--local-test] [--dry-run-plan]
#
#   --source DIR    build from this export tree. Without it the export runs into a fresh
#                   temp directory first. The private checkout is never built directly.
#                   In the public export (no scripts/export_public.sh) the current tree IS the
#                   export, so without --source the script builds from it.
#   --binaries DIR  directory holding whisper-cli, whisper-server and audiotee (the contents
#                   of oncue-macos-arm64.tar.gz). Without it scripts/build_macos_binaries.sh
#                   builds them from the source tree.
#   --out DIR       where the .dmg lands (default: ./dist)
#   --local-test    local test build: requires ONCUE_CERT_ID, ignores
#                   ONCUE_NOTARY_PROFILE. The app is signed with the Developer ID,
#                   verified and smoke-tested (Hardened Runtime) exactly as a release build, but
#                   the .dmg is NOT signed, NOT notarized and NOT stapled, and its name carries
#                   a -local-test suffix (OnCue-<version>-arm64-local-test.dmg) so it can never
#                   be mistaken for a release. Use it for every change that touches the bundle.
#   --dry-run-plan  print the steps the given flags and environment would take and exit;
#                   builds, signs and notarizes nothing.
#
# Every build compiles the shell from the export with build_oncue_shell.sh, then assemble_shell_app.py
# installs it as OnCue and moves the frozen engine to OnCue-runtime before the bundle gate.
# The bundle gate (scripts/check_bundle_gate.py) and the zip Mach-O check (scripts/check_zip_macho.py)
# run after py2app and before signing.
# Without ONCUE_CERT_ID, scripts/sign_app.py signs ad-hoc inside-out (identity -).
# With it (ADR-006 points 4, 5, 9) the app is signed inside-out with a Developer ID, the .dmg is
# signed, notarized and stapled, and the result is verified; scripts/sign_app.py does the work.
# With --local-test (a Developer ID is required) the app is signed and smoke-tested the same way,
# but the .dmg is left unsigned, unnotarized and unstapled and its name gets a -local-test suffix.
#
# After codesign --verify --strict and before the .dmg is made, scripts/smoke_app.sh runs on the
# signed app with SMOKE_REQUIRE_SHELL=1 and its transcription stage on. A failing smoke stops the build,
# so a crashing app never becomes a .dmg and never waits through notarization.
#   ONCUE_SKIP_SMOKE=1  skip the smoke (prints a loud warning and a line in the summary);
#                       refused with --local-test, which is defined as signed and smoke-tested
#
# The temp folder ($WORK, about 6 GB, removed on exit by a trap on success, failure and interrupt,
# once the .dmg is in --out) holds the venv, the binaries, the shell build, the staging folder and,
# without --source, the export. py2app writes the app to $SOURCE/dist/OnCue.app: that is inside the
# temp folder only when the export ran there; with --source (or in a public tree) it lands in that
# tree's dist/ and is NOT removed by the trap. ONCUE_KEEP_BUILD_TMP=1 keeps the temp folder and
# prints its path.
#   ONCUE_CERT_ID         identity name, e.g. "Developer ID Application: Name (TEAMID)"
#   ONCUE_NOTARY_PROFILE  notarytool keychain profile (xcrun notarytool store-credentials)

set -euo pipefail
# The pre-rebrand SALES_COPILOT_* names still work for this release.
for _name in CERT_ID NOTARY_PROFILE NOTARY_POLL_SECONDS NOTARY_TIMEOUT NOTARY_MAX_WAIT; do
    _old="SALES_COPILOT_$_name" _new="ONCUE_$_name"
    if [[ -z "${!_new:-}" && -n "${!_old:-}" ]]; then
        echo "$_old is deprecated; use $_new" >&2; export "$_new=${!_old}"
    fi
done

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
SOURCE="" BINARIES="" OUT_DIR="$PWD/dist"
LOCAL_TEST=0 PLAN_ONLY=0

die() { echo "ERROR: $*" >&2; exit 1; }

while (($#)); do
    case "$1" in
        --source) SOURCE="${2:?--source needs a directory}"; shift 2 ;;
        --binaries) BINARIES="${2:?--binaries needs a directory}"; shift 2 ;;
        --out) OUT_DIR="${2:?--out needs a directory}"; shift 2 ;;
        --local-test) LOCAL_TEST=1; shift ;;
        --dry-run-plan) PLAN_ONLY=1; shift ;;
        *) die "unknown argument: $1" ;;
    esac
done

CERT_ID="${ONCUE_CERT_ID:-}"
if ((LOCAL_TEST)); then
    # The whole point of a local test build is Hardened Runtime, which only a real identity gives.
    [[ -n "$CERT_ID" ]] || die "--local-test needs ONCUE_CERT_ID (a Developer ID Application identity): the point is to test the signed app under Hardened Runtime"
    # The mode is defined as signed and smoke-tested; skipping the smoke would make that a false claim.
    [[ "${ONCUE_SKIP_SMOKE:-0}" != "1" ]] \
        || die "--local-test always smoke-tests the signed app; ONCUE_SKIP_SMOKE=1 contradicts it"
    [[ -z "${ONCUE_NOTARY_PROFILE:-}" ]] \
        || echo "NOTE: --local-test does not notarize; ONCUE_NOTARY_PROFILE is ignored" >&2
else
    # Refuse before the long build: a Developer ID build without a notarization profile cannot ship.
    [[ -z "$CERT_ID" || -n "${ONCUE_NOTARY_PROFILE:-}" ]] \
        || die "ONCUE_CERT_ID is set but ONCUE_NOTARY_PROFILE is not (a notarytool keychain profile name)"
fi

# --dry-run-plan: report the mode and the steps for these flags and environment, then exit.
# It runs before the platform check and the temp folder so it is safe on any machine.
if ((PLAN_ONLY)); then
    PLAN_SOURCE="${SOURCE:-$REPO_ROOT}"
    VERSION="$( { sed -n 's/^version = "\(.*\)"/\1/p' "$PLAN_SOURCE/pyproject.toml" 2>/dev/null || true; } | head -n 1)"
    [[ -n "$VERSION" ]] || die "no version in $PLAN_SOURCE/pyproject.toml"
    DMG_SUFFIX=""
    if ((LOCAL_TEST)); then
        MODE="local-test"; DMG_SUFFIX="-local-test"
        SIGN="Developer ID inside-out via scripts/sign_app.py (hardened runtime)"
        DMG_SIGN="no"; NOTARIZE="no"; STAPLE="no"
    elif [[ -n "$CERT_ID" ]]; then
        MODE="release"
        SIGN="Developer ID inside-out via scripts/sign_app.py (hardened runtime)"
        DMG_SIGN="yes"; NOTARIZE="yes"; STAPLE="yes"
    else
        MODE="ad-hoc"
        SIGN="ad-hoc inside-out via scripts/sign_app.py (identity -)"
        DMG_SIGN="no"; NOTARIZE="no"; STAPLE="no"
    fi
    SMOKE="scripts/smoke_app.sh on the signed app, SMOKE_REQUIRE_SHELL=1, transcription on"
    if [[ "${ONCUE_SKIP_SMOKE:-0}" == "1" ]]; then
        SMOKE="SKIPPED (ONCUE_SKIP_SMOKE=1)"
    fi
    echo "=== Dry-run plan (nothing is built, signed or notarized) ==="
    echo "mode: $MODE"
    echo "dmg: $OUT_DIR/OnCue-${VERSION}-arm64${DMG_SUFFIX}.dmg"
    echo "shell: $PLAN_SOURCE/scripts/build_oncue_shell.sh -> assemble_shell_app.py"
    echo "gate: scripts/check_bundle_gate.py"
    echo "sign: $SIGN"
    echo "verify: codesign --verify --strict on the app"
    echo "smoke: $SMOKE"
    echo "dmg-sign: $DMG_SIGN"
    echo "notarize: $NOTARIZE"
    echo "staple: $STAPLE"
    exit 0
fi

[[ "$(uname -s)" == "Darwin" && "$(uname -m)" == "arm64" ]] || die "this build needs an Apple Silicon Mac"

# shellcheck source=scripts/safe_tmp_rm.sh
source "$SCRIPT_DIR/safe_tmp_rm.sh"
WORK="$(mktemp -d "${TMPDIR:-/tmp}/oncue-build.XXXXXX")"
cleanup_work() {
    local status=$?
    trap - EXIT
    if [[ "${ONCUE_KEEP_BUILD_TMP:-0}" == "1" ]]; then
        echo "=== Build temp folder kept: $WORK ===" >&2
    else
        safe_tmp_rm "$WORK" || echo "WARNING: build temp folder $WORK was not removed" >&2
    fi
    exit "$status"
}
trap cleanup_work EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
echo "=== Work directory: $WORK ==="

# 1. Build source: always an export tree.
# The public export leaves export_public.sh out: its absence marks the public tree.
PUBLIC_TREE=0
[[ -f "$REPO_ROOT/scripts/export_public.sh" ]] || PUBLIC_TREE=1
if [[ -z "$SOURCE" ]]; then
    if ((PUBLIC_TREE)); then
        echo "=== Public tree: building from $REPO_ROOT ==="
        SOURCE="$REPO_ROOT"
    else
        echo "=== Running the public export ==="
        bash "$REPO_ROOT/scripts/export_public.sh" "$WORK/export"
        SOURCE="$WORK/export"
    fi
fi
SOURCE="$(cd "$SOURCE" && pwd -P)"
if ((! PUBLIC_TREE)); then
    [[ "$SOURCE" != "$(cd "$REPO_ROOT" && pwd -P)" ]] || die "refusing to build from the private checkout; pass an export tree"
fi
[[ -f "$SOURCE/setup_app.py" && -d "$SOURCE/src/oncue" ]] || die "$SOURCE is not an export tree (no setup_app.py or src/oncue)"
[[ ! -e "$SOURCE/.vnx" && ! -e "$SOURCE/claudedocs" ]] || die "$SOURCE holds private paths; it is not the public export"
VERSION="$(sed -n 's/^version = "\(.*\)"/\1/p' "$SOURCE/pyproject.toml" | head -n 1)"
[[ -n "$VERSION" ]] || die "no version in $SOURCE/pyproject.toml"

# 2. Prebuilt programs.
if [[ -z "$BINARIES" ]]; then
    echo "=== Building whisper.cpp and AudioTee ==="
    bash "$SOURCE/scripts/build_macos_binaries.sh" "$WORK/binaries"
    BINARIES="$WORK/binaries/work/verify"
fi
BINARIES="$(cd "$BINARIES" && pwd -P)"
for tool in whisper-cli whisper-server audiotee; do
    [[ -x "$BINARIES/$tool" ]] || die "$BINARIES/$tool is missing or not executable"
done

# 3. py2app.
echo "=== Building OnCue.app with py2app ==="
# 3.12: the newest Python all the extras (semantic-router, mlx-whisper) support; override with ONCUE_BUILD_PYTHON.
"${ONCUE_BUILD_PYTHON:-python3.12}" -m venv "$WORK/venv"
"$WORK/venv/bin/python" -m pip install --quiet --upgrade pip py2app
# silero-vad needs a torch that still has torch.jit.load: the tested constraints keep it there.
[[ -f "$SOURCE/constraints.txt" ]] || die "$SOURCE/constraints.txt is missing"
"$WORK/venv/bin/python" -m pip install --quiet -c "$SOURCE/constraints.txt" "${SOURCE}[full]"
(cd "$SOURCE" && ONCUE_BINARIES_DIR="$BINARIES" "$WORK/venv/bin/python" setup_app.py py2app)
APP="$SOURCE/dist/OnCue.app"
[[ -d "$APP" ]] || die "py2app did not produce $APP"

# 3b. Build the shell from the same export and assemble it around the frozen engine.
SHELL_BINARY="$(bash "$SOURCE/scripts/build_oncue_shell.sh" "$WORK/shell")"
python3 "$SOURCE/scripts/assemble_shell_app.py" "$APP" "$SHELL_BINARY"

# 4. Bundle gate: before any signing. Uses the forbidden list of the checkout this script lives in.
echo "=== Bundle gate ==="
if ((PUBLIC_TREE)); then
    python3 "$REPO_ROOT/scripts/check_bundle_gate.py" "$APP" --forbidden-file "$REPO_ROOT/scripts/bundle_forbidden_paths.txt"
else
    python3 "$REPO_ROOT/scripts/check_bundle_gate.py" "$APP" --export-script "$REPO_ROOT/scripts/export_public.sh"
fi

# 4b. Zip Mach-O check: codesign cannot reach a Mach-O inside python312.zip, so none may be left there.
echo "=== Zip Mach-O check ==="
python3 "$REPO_ROOT/scripts/check_zip_macho.py" "$APP"

# 5. Signing. py2app leaves padding and a stale signature on copied libraries; trim them first.
python3 "$REPO_ROOT/scripts/normalize_bundle_macho.py" "$APP"
if [[ -n "$CERT_ID" ]]; then
    echo "=== Developer ID signing (inside-out, hardened runtime) ==="
    python3 "$REPO_ROOT/scripts/sign_app.py" app "$APP" --identity "$CERT_ID" \
        --entitlements "$REPO_ROOT/scripts/oncue.entitlements"
else
    echo "=== Ad-hoc signing (inside-out) ==="
    python3 "$REPO_ROOT/scripts/sign_app.py" app "$APP" --identity - \
        --entitlements "$REPO_ROOT/scripts/oncue.entitlements"
fi
codesign --verify --strict "$APP"

# 5b. Smoke the signed app before it becomes a .dmg. The notarized 1.0.0 passed every release step and
# then crashed on its first real transcription (Hardened Runtime killed the process when numba loaded),
# so no .dmg may be made from an app that fails the transcription smoke -- and no build may wait hours
# in notarization for it. ONCUE_SKIP_SMOKE=1 is the only way past this; it says so loudly.
if [[ "${ONCUE_SKIP_SMOKE:-0}" == "1" ]]; then
    echo "WARNING: ONCUE_SKIP_SMOKE=1 - the signed app is NOT smoke-tested before packaging; a crashing app would become a .dmg" >&2
    SMOKE_SUMMARY="smoke: SKIPPED (ONCUE_SKIP_SMOKE=1)"
else
    echo "=== Smoke test of the signed app (with transcription) ==="
    SMOKE_REQUIRE_SHELL=1 bash "$REPO_ROOT/scripts/smoke_app.sh" "$APP" \
        || die "the signed app failed the smoke test; no .dmg was made"
    SMOKE_SUMMARY="smoke: passed on the signed app (with transcription)"
fi

# 6. .dmg. A local test build gets a -local-test suffix so it can never pass for a release.
DMG_SUFFIX=""
if ((LOCAL_TEST)); then
    DMG_SUFFIX="-local-test"
fi
DMG="$OUT_DIR/OnCue-${VERSION}-arm64${DMG_SUFFIX}.dmg"
mkdir -p "$OUT_DIR" "$WORK/stage"
cp -a "$APP" "$WORK/stage/"
ln -s /Applications "$WORK/stage/Applications"
hdiutil create -volname "OnCue" -srcfolder "$WORK/stage" -ov -format UDZO "$DMG" >/dev/null
echo "=== DMG: $DMG ==="
if ((LOCAL_TEST)); then
    echo "local test build: the .dmg is not signed, not notarized and not stapled"
elif [[ -n "$CERT_ID" ]]; then
    echo "=== Signing and notarizing the .dmg ==="
    python3 "$REPO_ROOT/scripts/sign_app.py" dmg "$DMG" --identity "$CERT_ID" \
        --profile "$ONCUE_NOTARY_PROFILE"
    echo "=== Verification ==="
    python3 "$REPO_ROOT/scripts/sign_app.py" verify "$APP" "$DMG"
fi

# 7. Size.
echo "DMG size: $(du -h "$DMG" | awk '{print $1}')"
echo "App size: $(du -sh "$APP" | awk '{print $1}')"
echo "Largest components of the bundle:"
du -sk "$APP"/Contents/Resources/lib/python*/* "$APP"/Contents/Frameworks/* \
    "$APP"/Contents/Resources/{config,dashboard,presentation,vendor,bin,scripts} 2>/dev/null \
    | sort -rn | head -3 | awk '{printf "  %.1f MB  %s\n", $1/1024, $2}'
echo "App: $APP"
echo "$SMOKE_SUMMARY"
if ((LOCAL_TEST)); then
    echo "=== LOCAL TEST BUILD: signed with the Developer ID and smoke-tested, NOT notarized, NOT for distribution ==="
fi
