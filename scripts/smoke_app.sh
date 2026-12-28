#!/bin/bash
# Smoke test of a built OnCue.app: copy it outside the repo, start it with an empty
# PYTHONPATH and no venv on PATH, wait for the one server, check the start page,
# transcribe a planted recording, stop the app. Exit 0 = pass, non-zero = fail.
#
# Usage: bash scripts/smoke_app.sh <OnCue.app> [timeout_seconds]
#   SMOKE_TIMEOUT  seconds to wait for the server (default 90; the argument wins)
#   SMOKE_KEEP    set to 1 to keep the temp copy (app, app.log, home) and print its path
#   SMOKE_PORT     port for the one server (default 18760, not the real 8760)
#   SMOKE_STOP_TIMEOUT  seconds to wait after SIGTERM before SIGKILL (default 45); a SIGKILL fails the smoke
#
# Shell checks are on by default: require the shell and its child runtime.
#   SMOKE_REQUIRE_SHELL  0 = skip shell checks for isolated smoke-stage tests
#   SMOKE_REQUIRE_BAR    legacy flag requiring the bundle interpreter; no separate bar in the app
#   SMOKE_SHELL_VERSION_TIMEOUT  seconds to wait for `OnCue --shell-version` (default 60). The check is
#                        about identity, not speed: the first launch of a freshly signed bundle can be
#                        slow, later launches are not. The measured duration is printed on success.
# This script accepts .app bundles only; standalone tarball bars are not tested here.
#
# Transcription stage (on by default). Before the app starts, the smoke plants one finished but
# untranscribed session in its own HOME, where the frozen app looks
# (<HOME>/Library/Application Support/OnCue/data/sessions/<YYYYMMDD-HHMMSS>/), and links a
# whisper.cpp model into the same HOME. After /status answers it waits for the app to write
# transcript.md. This is the check that catches an app that starts and serves pages but crashes on
# its first real transcription (under Hardened Runtime, say). A missing model fails the smoke; the
# smoke never downloads one.
#   SMOKE_TRANSCRIBE=0          turn the transcription stage off
#   SMOKE_TRANSCRIBE_TIMEOUT    seconds to wait for transcript.md (default 240)
#   SMOKE_MODEL                 whisper.cpp model to link into the smoke HOME (default
#                               <repo>/vendor/whisper.cpp/models/ggml-large-v3-turbo.bin)
#   SMOKE_AUDIO                 WAV used as the prospect track (default
#                               tests/fixtures/entity_recall_demo/sample.wav; converted with afconvert
#                               to 16 kHz mono 16-bit when it is not)
#
# A real recording instead of the planted session (manual run on a Mac that already gave OnCue
# microphone and system-audio permission -- the first such run shows the permission prompts):
#   SMOKE_RECORD=1              connect to the recorder websocket, start, record, stop, wait for the
#                               transcript. A silent room may produce no words; that is a WARNING, not
#                               a failure, because the check is that the app survives.
#   SMOKE_RECORD_SECONDS        seconds to record (default 10)
#
# The bundled libraries: the interpreter in Contents/MacOS runs with -S (no site-packages of the machine) and
# -P (the working directory is not prepended to sys.path under -c) and a PYTHONPATH of only the bundle's
# lib/python3.12, python312.zip and lib-dynload, so a package missing from the bundle fails instead of coming
# from the build machine or the directory the script was started in. PortAudio loads through sounddevice and
# the packages that carry dylibs import. Their binaries
# must sit as real files in the bundle (not inside python312.zip) to be signed and notarized.
#   SMOKE_IMPORT_MODULES  space-separated modules to import (default below)
# A bundle without Contents/MacOS/python skips the check unless shell checks or SMOKE_REQUIRE_BAR=1 require it.
#
# The one server answers /status (JSON with phase, pid, coach and silence_prompt) as its health
# signal and owns exactly one listening port: the notetaker and Live coach share it. The start page
# is "/", the notetaker UI.

set -euo pipefail

APP_SRC="${1:?usage: smoke_app.sh <OnCue.app> [timeout_seconds]}"
TIMEOUT="${2:-${SMOKE_TIMEOUT:-90}}"
PORT="${SMOKE_PORT:-18760}"
[[ -d "$APP_SRC/Contents/MacOS" ]] || { echo "FAIL: $APP_SRC is not an app bundle" >&2; exit 1; }

SHELL_REQUIRED="${SMOKE_REQUIRE_SHELL:-1}"
check_shell_bundle() {
    [[ -x "$1/Contents/MacOS/OnCue-runtime" ]] || { echo 'FAIL: no OnCue-runtime' >&2; return 1; }
    python3 - "$1" "${SMOKE_SHELL_VERSION_TIMEOUT:-60}" <<'PYTHON'
import pathlib, plistlib, subprocess, sys, time
bundle = pathlib.Path(sys.argv[1])
version = plistlib.loads((bundle / "Contents/Info.plist").read_bytes())["CFBundleShortVersionString"]
limit = sys.argv[2]
started = time.monotonic()
try:
    result = subprocess.run([str(bundle / "Contents/MacOS/OnCue"), "--shell-version"],
                            capture_output=True, text=True, check=True, timeout=float(limit))
except subprocess.TimeoutExpired:
    raise SystemExit(f"FAIL: OnCue --shell-version did not answer within {limit} s") from None
elapsed = time.monotonic() - started
if not isinstance(version, str) or not version or result.stdout.strip() != version:
    raise SystemExit("FAIL: OnCue --shell-version did not match the bundle")
print(f"shell-version: {version} in {elapsed:.2f} s")
PYTHON
}
check_shell_runtime() {
    python3 -c 'import json,sys; assert json.load(open(sys.argv[1]))["app"] == "oncue"' "$1" \
        || { echo 'FAIL: /status identity is not oncue' >&2; return 1; }
    # Compare by resolved path: the kernel may report /var/... where the expected path is /private/var/...
    ps -axo ppid=,comm= | python3 -c '
import os, sys
parent, exe = sys.argv[1], os.path.realpath(sys.argv[2])
# Read all of ps first: exiting on the first match would close the pipe while ps still writes (SIGPIPE).
found = False
for line in sys.stdin.read().splitlines():
    fields = line.strip().split(None, 1)
    if len(fields) == 2 and fields[0] == parent and os.path.realpath(fields[1]) == exe:
        found = True
raise SystemExit(0 if found else 1)' "$2" "$3/Contents/MacOS/OnCue-runtime" \
        || { echo 'FAIL: OnCue-runtime is not a shell child' >&2; return 1; }
}
if [[ "$SHELL_REQUIRED" == "1" ]]; then check_shell_bundle "$APP_SRC"; fi

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
# shellcheck source=scripts/safe_tmp_rm.sh
source "$REPO_ROOT/scripts/safe_tmp_rm.sh"
WORK="$(cd "$(mktemp -d "${TMPDIR:-/tmp}/oncue-smoke.XXXXXX")" && pwd -P)"
PID=""
# Print the PIDs of every descendant of $1 (children first listed per level), so the SIGKILL path
# can stop the app's whole process tree, not just the process the smoke started.
descendants_of() {
    local child
    for child in $(pgrep -P "$1" 2>/dev/null); do
        echo "$child"
        descendants_of "$child"
    done
}
# SIGTERM first, SIGKILL when the app is still alive after SMOKE_STOP_TIMEOUT seconds, so an app that
# ignores SIGTERM cannot stop the EXIT handler from removing the temp folder. Returns 1 when it had
# to send SIGKILL.
stop_app() {
    [[ -n "$PID" ]] || return 0
    kill -TERM "$PID" 2>/dev/null || true
    local waited=0 killed=0 limit="${SMOKE_STOP_TIMEOUT:-45}"
    while kill -0 "$PID" 2>/dev/null && ((waited < limit * 10)); do
        sleep 0.1
        waited=$((waited + 1))
    done
    if kill -0 "$PID" 2>/dev/null; then
        echo "FAIL: app ignored SIGTERM for ${limit}s; sending SIGKILL" >&2
        killed=1
        # Collect the tree before killing the parent: a wrapper that loops over its server would
        # otherwise respawn it, and the server would be reparented out of reach.
        local tree
        tree="$(descendants_of "$PID")"
        kill -STOP "$PID" 2>/dev/null || true
        # shellcheck disable=SC2086
        [[ -z "$tree" ]] || kill -KILL $tree 2>/dev/null || true
        kill -KILL "$PID" 2>/dev/null || true
    fi
    wait "$PID" 2>/dev/null || true
    PID=""
    return "$killed"
}
# On exit: stop the app, then remove the temp copy unless SMOKE_KEEP=1. The failure branches
# below print the tail of app.log before they exit, so the log is shown before it is removed.
on_exit() {
    local status=$?
    trap - EXIT
    # An earlier failure keeps its own exit code.
    stop_app || ((status != 0)) || status=1
    if [[ "${SMOKE_KEEP:-0}" == "1" ]]; then
        echo "Smoke temp folder kept: $WORK" >&2
    else
        safe_tmp_rm "$WORK" || echo "WARNING: smoke temp folder $WORK was not removed" >&2
    fi
    exit "$status"
}
trap on_exit EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

case "$WORK" in "$REPO_ROOT"/*) echo "FAIL: temp dir is inside the repo" >&2; exit 1 ;; esac
mkdir -p "$WORK/home"
cp -a "$APP_SRC" "$WORK/OnCue.app"


# Import check. The module name that fails is in the message; sounddevice must also load PortAudio, and
# silero_vad must load its model from the bundle and score one window. oncue.websocket.hub must be allowed to ask.
BUNDLE_PY="$WORK/OnCue.app/Contents/MacOS/python"
BUNDLE_LIB="$WORK/OnCue.app/Contents/Resources/lib"
BUNDLE_PYPATH="$BUNDLE_LIB/python3.12:$BUNDLE_LIB/python312.zip:$BUNDLE_LIB/python3.12/lib-dynload"
IMPORT_NOTE="imports: no bundle interpreter (skipped)"
if [[ -x "$BUNDLE_PY" ]]; then
    IMPORT_MODULES="${SMOKE_IMPORT_MODULES:-sounddevice mlx.core llvmlite.binding google.genai silero_vad oncue.websocket.hub}"
    for mod in $IMPORT_MODULES; do
        code="import $mod"
        [[ "$mod" == "sounddevice" ]] && code="import sounddevice; sounddevice.get_portaudio_version()"
        [[ "$mod" == "silero_vad" ]] && code="import torch; from oncue.modules.talk_time.vad import load_silero_model; load_silero_model()(torch.zeros(512), 16000)"
        # The question to record must work with an empty HOME: no login agent, no .env (OI-172).
        [[ "$mod" == "oncue.websocket.hub" ]] && code="import sys; sys.frozen = 'macosx_app'; from oncue.websocket import hub; gate = hub._make_autostart_monitor(one_server=True).consent_arm_check(); assert gate.ok, gate.message"
        if ! env -i HOME="$WORK/home" PATH="/usr/bin:/bin:/usr/sbin:/sbin" PYTHONPATH="$BUNDLE_PYPATH" \
            "$BUNDLE_PY" -S -P -c "$code" >"$WORK/import.log" 2>&1; then
            echo "FAIL: the bundled python cannot import $mod" >&2
            tail -n 15 "$WORK/import.log" >&2
            exit 1
        fi
    done
    IMPORT_NOTE="imports ok: $IMPORT_MODULES"
elif [[ "${SMOKE_REQUIRE_BAR:-0}" == "1" || "$SHELL_REQUIRED" == "1" ]]; then
    echo "FAIL: the bundle has no interpreter at $BUNDLE_PY" >&2
    exit 1
fi

listeners() { lsof -nP -iTCP:"$PORT" -sTCP:LISTEN -t 2>/dev/null || true; }
if [[ -n "$(listeners)" ]]; then
    echo "FAIL: port $PORT is already in use" >&2
    exit 1
fi

# Everything below explains a failed wait. It only writes to stderr and never changes the
# exit code, so the FAIL messages and exit codes stay what the tests assert on.
diagnose_failure() {
    local state="dead"
    if kill -0 "$PID" 2>/dev/null; then state="alive"; fi
    echo "diagnostics: app pid $PID is $state" >&2

    # $PID and every descendant, one ps line per process. pgrep -P lists the direct
    # children; the loop walks down from there.
    echo "diagnostics: ps for the app and its children (pid,ppid,stat,etime,command):" >&2
    local pids=("$PID") i=0 kid
    while (( i < ${#pids[@]} )); do
        while IFS= read -r kid; do
            [[ -n "$kid" ]] && pids+=("$kid")
        done < <(pgrep -P "${pids[$i]}" 2>/dev/null || true)
        i=$((i + 1))
    done
    ps -o pid,ppid,stat,etime,command -p "$(IFS=,; echo "${pids[*]}")" >&2 || true

    echo "diagnostics: listeners on port $PORT:" >&2
    lsof -nP -iTCP:"$PORT" -sTCP:LISTEN >&2 || true

    # A final curl with its stderr kept: a refused or timed-out connection reads
    # differently from a server that answers with an error status.
    echo "diagnostics: last curl error for http://127.0.0.1:$PORT/status:" >&2
    local curl_status=0
    curl -m 2 --no-progress-meter "http://127.0.0.1:$PORT/status" \
        >/dev/null 2>"$WORK/curl-diagnostic.err" || curl_status=$?
    if [[ -s "$WORK/curl-diagnostic.err" ]]; then
        sed 's/^/diagnostics: /' "$WORK/curl-diagnostic.err" >&2
    else
        echo "diagnostics: curl: (no stderr output)" >&2
    fi
    echo "diagnostics: curl exit code: $curl_status" >&2
}

# True when $1 is the app process $PID or one of its descendants.
is_app_process() {
    local candidate="$1"
    [[ "$candidate" == "$PID" ]] && return 0
    # Walk up from the listener: its ancestors must include $PID.
    local cur="$candidate" parent
    while [[ -n "$cur" && "$cur" != "1" && "$cur" != "0" ]]; do
        [[ "$cur" == "$PID" ]] && return 0
        parent="$(ps -o ppid= -p "$cur" 2>/dev/null | tr -d ' ')"
        cur="$parent"
    done
    return 1
}

# ---- The transcription stage ---------------------------------------------------------------
# The frozen app reads and writes under $HOME/Library/Application Support/OnCue
# (src/oncue/core/paths.py), so the stage prepares that tree before the app starts.
APP_SUPPORT="$WORK/home/Library/Application Support/OnCue"
# src/oncue/core/model_download.py MODEL_FILE: the one name the frozen app looks for.
MODEL_FILE_NAME="ggml-large-v3-turbo.bin"
TRANSCRIBE="${SMOKE_TRANSCRIBE:-1}"
RECORD="${SMOKE_RECORD:-0}"
TRANSCRIBE_TIMEOUT="${SMOKE_TRANSCRIBE_TIMEOUT:-240}"
PLANTED_SESSION=""
TRANSCRIBE_NOTE="transcription: off"
# How a dead app is described while transcription was expected; also used before /status, because
# the app starts the planted transcription before it serves its first request.
if [[ "$RECORD" == "1" ]]; then
    TRANSCRIBE_WHERE="during the recorded transcription"
else
    TRANSCRIBE_WHERE="during transcription of the planted session"
fi

# Link the model the app expects from SMOKE_MODEL. A missing model fails here, before the app
# starts a 1.6 GB download (and long before the build spends hours in notarization).
prepare_transcription_home() {
    local model model_abs
    model="${SMOKE_MODEL:-$REPO_ROOT/vendor/whisper.cpp/models/$MODEL_FILE_NAME}"
    if [[ ! -f "$model" ]]; then
        echo "FAIL: the transcription smoke needs a whisper.cpp model; SMOKE_MODEL=$model does not exist." >&2
        echo "      Point SMOKE_MODEL at a ggml model file, or set SMOKE_TRANSCRIBE=0 to skip transcription." >&2
        exit 1
    fi
    model_abs="$(cd "$(dirname "$model")" && pwd -P)/$(basename "$model")"
    mkdir -p "$APP_SUPPORT/models"
    ln -sf "$model_abs" "$APP_SUPPORT/models/$MODEL_FILE_NAME"
}

# One finished-but-untranscribed session, exactly as the recorder finalizes it, with the
# .transcribe-pending marker the one server (notetaker recovery) queues at startup.
plant_session() {
    local sessions_dir="$APP_SUPPORT/data/sessions" session_id session_dir audio check
    session_id="$(date +%Y%m%d-%H%M%S)"
    session_dir="$sessions_dir/$session_id"
    mkdir -p "$session_dir"
    chmod 700 "$session_dir"
    audio="${SMOKE_AUDIO:-$REPO_ROOT/tests/fixtures/entity_recall_demo/sample.wav}"
    if [[ ! -f "$audio" ]]; then
        echo "FAIL: SMOKE_AUDIO=$audio does not exist" >&2
        exit 1
    fi
    check="$(python3 - "$audio" <<'PY'
import sys, wave
try:
    with wave.open(sys.argv[1], "rb") as w:
        good = (w.getnchannels(), w.getframerate(), w.getsampwidth()) == (1, 16000, 2)
except (wave.Error, OSError):
    good = False
print("ok" if good else "convert")
PY
)" || { echo "FAIL: cannot inspect SMOKE_AUDIO=$audio" >&2; exit 1; }
    case "$check" in
        ok) cp "$audio" "$session_dir/prospect.wav" ;;
        convert)
            afconvert -f WAVE -d LEI16@16000 -c 1 "$audio" "$session_dir/prospect.wav" \
                || { echo "FAIL: afconvert could not turn SMOKE_AUDIO=$audio into 16 kHz mono 16-bit" >&2; exit 1; }
            ;;
        *) echo "FAIL: cannot inspect SMOKE_AUDIO=$audio" >&2; exit 1 ;;
    esac
    python3 - "$session_dir" "$session_id" <<'PY' \
        || { echo "FAIL: could not write the planted session in $session_dir" >&2; exit 1; }
import datetime as dt
import json
import sys
import wave
from pathlib import Path

session_dir = Path(sys.argv[1])
session_id = sys.argv[2]
sample_rate = 16000
# A short silent self track: the recorder writes one WAV per stream, and the prospect track carries
# the speech the transcript is checked for. Generated here, so no binary fixture is added.
with wave.open(str(session_dir / "self.wav"), "wb") as out:
    out.setnchannels(1)
    out.setsampwidth(2)
    out.setframerate(sample_rate)
    out.writeframes(b"\x00\x00" * sample_rate)


def duration_ms(name: str) -> tuple[int, int]:
    with wave.open(str(session_dir / name), "rb") as w:
        rate, frames = w.getframerate(), w.getnframes()
    if rate <= 0:
        raise SystemExit(f"{name} has no sample rate")
    return int(round(frames * 1000 / rate)), rate


prospect_ms, rate = duration_ms("prospect.wav")
self_ms, _ = duration_ms("self.wav")
started = dt.datetime.strptime(session_id, "%Y%m%d-%H%M%S")
duration_ms = max(prospect_ms, self_ms)
metadata = {
    "session_id": session_id,
    "started_at": started.astimezone().isoformat(),
    "ended_at": (started + dt.timedelta(milliseconds=duration_ms)).astimezone().isoformat(),
    "duration_ms": duration_ms,
    "duration_ms_per_stream": {"prospect": prospect_ms, "self": self_ms},
    "end_padding_ms": {"prospect": 0, "self": 0},
    "sample_rate": rate,
    "channels": 1,
    "stream_labels": ["prospect", "self"],
}
(session_dir / "metadata.json").write_text(json.dumps(metadata, indent=2), encoding="utf-8")
PY
    chmod 600 "$session_dir"/*.wav "$session_dir/metadata.json" 2>/dev/null || true
    : >"$session_dir/.transcribe-pending"
    PLANTED_SESSION="$session_dir"
}

# Words with at least one letter in the transcript body, after the [MM:SS] LABEL: prefix. Header
# lines and placeholders such as "(No speech detected.)" carry none.
count_transcript_words() {
    python3 - "$1" <<'PY'
import re
import sys

prefix = re.compile(r"^\[\d+:\d+\]\s+[^:]+:\s*(.*)$")
words = 0
with open(sys.argv[1], encoding="utf-8") as fh:
    for line in fh:
        match = prefix.match(line.rstrip("\n"))
        if match:
            words += sum(1 for word in match.group(1).split() if any(ch.isalpha() for ch in word))
print(words)
PY
}

# Say how a dead app ended (a SIGKILL reads as "signal 9"), show the tail of app.log and point at
# the macOS crash report of that minute. $1 completes the sentence, e.g. "during transcription".
report_dead_app() {
    local where="$1" status=0
    # wait returns 128+N for a child killed by signal N; "|| status=$?" keeps set -e from exiting
    # with that code before the FAIL message is printed.
    wait "$PID" 2>/dev/null || status=$?
    if ((status > 128)); then
        echo "FAIL: the app was killed by signal $((status - 128)) $where" >&2
    else
        echo "FAIL: the app exited with status $status $where" >&2
    fi
    echo "diagnostics: tail of app.log ($WORK/app.log):" >&2
    tail -n 40 "$WORK/app.log" >&2 || true
    echo "diagnostics: look in ${HOME:-~}/Library/Logs/DiagnosticReports for an OnCue-*.ips from this minute" >&2
    diagnose_failure
    PID=""
    exit 1
}

# The app died while the transcript was still expected.
app_died_during_transcription() {
    report_dead_app "$TRANSCRIBE_WHERE"
}

# Wait for transcript.md (or a failure) with the app still running. require_words=1 for the planted
# session (the sample carries speech); 0 for a real recording, where a silent room is only a warning.
wait_for_transcript() {
    local session_dir="$1" require_words="$2" transcript failed started_at deadline words
    transcript="$session_dir/transcript.md"
    failed="$session_dir/transcription-failed.txt"
    started_at=$SECONDS
    deadline=$((SECONDS + TRANSCRIBE_TIMEOUT))
    while :; do
        if [[ -f "$transcript" ]]; then
            words="$(count_transcript_words "$transcript")" \
                || { echo "FAIL: cannot read $transcript" >&2; exit 1; }
            [[ "$words" =~ ^[0-9]+$ ]] || { echo "FAIL: word count '$words' from $transcript is not a number" >&2; exit 1; }
            if ((words >= 3)); then
                TRANSCRIBE_NOTE="transcription: $words words in $((SECONDS - started_at))s"
                echo "PASS: transcription wrote $words words in $((SECONDS - started_at))s" >&2
                return 0
            fi
            if [[ "$require_words" == "1" ]]; then
                echo "FAIL: transcript.md holds $words words with letters after $((SECONDS - started_at))s, expected at least 3" >&2
                echo "diagnostics: transcript.md:" >&2
                cat "$transcript" >&2 || true
                exit 1
            fi
            TRANSCRIBE_NOTE="transcription: no words in $((SECONDS - started_at))s (warning)"
            echo "WARNING: transcript.md holds no words ($words); a silent room can produce this. The app survived." >&2
            return 0
        fi
        if [[ -f "$failed" ]]; then
            echo "FAIL: the app wrote $failed:" >&2
            cat "$failed" >&2 || true
            echo "diagnostics: tail of app.log ($WORK/app.log):" >&2
            tail -n 40 "$WORK/app.log" >&2 || true
            exit 1
        fi
        if ! kill -0 "$PID" 2>/dev/null; then
            app_died_during_transcription
        fi
        if ((SECONDS >= deadline)); then
            echo "FAIL: no transcript.md in $session_dir within ${TRANSCRIBE_TIMEOUT}s (SMOKE_TRANSCRIBE_TIMEOUT)" >&2
            echo "diagnostics: tail of app.log ($WORK/app.log):" >&2
            tail -n 40 "$WORK/app.log" >&2 || true
            diagnose_failure
            exit 1
        fi
        sleep 1
    done
}

# SMOKE_RECORD=1: drive the recorder page's own websocket actions (start with no chosen mic, stop),
# then read the session directory the app reports in its "stopped" message.
run_record_stage() {
    local py="" candidate out_file session_dir
    for candidate in "$REPO_ROOT/.venv/bin/python" "$(command -v python3 2>/dev/null)"; do
        [[ -n "$candidate" && -x "$candidate" ]] || continue
        if "$candidate" -c 'import websockets' >/dev/null 2>&1; then py="$candidate"; break; fi
    done
    if [[ -z "$py" ]]; then
        echo "FAIL: SMOKE_RECORD=1 needs a Python with the 'websockets' package; neither" >&2
        echo "      $REPO_ROOT/.venv/bin/python nor python3 has it." >&2
        exit 1
    fi
    out_file="$WORK/recorded-session.txt"
    "$py" - "$PORT" "${SMOKE_RECORD_SECONDS:-10}" "$out_file" <<'PY' \
        || { echo "FAIL: the websocket start/stop cycle failed" >&2; tail -n 40 "$WORK/app.log" >&2; exit 1; }
import asyncio
import json
import sys


async def main() -> None:
    import websockets

    port = int(sys.argv[1])
    seconds = float(sys.argv[2])
    out_path = sys.argv[3]
    uri = f"ws://127.0.0.1:{port}/ws"
    session = None
    loop = asyncio.get_running_loop()
    async with websockets.connect(uri, max_size=None) as ws:
        await ws.send(json.dumps({"action": "start"}))
        started = False
        deadline = loop.time() + 60
        while not started:
            remaining = deadline - loop.time()
            if remaining <= 0:
                raise SystemExit("the app did not report a running recording within 60s")
            msg = json.loads(await asyncio.wait_for(ws.recv(), timeout=remaining))
            if msg.get("type") == "error":
                raise SystemExit(f"the app refused to start: {msg.get('reason')}")
            if msg.get("type") == "state" and msg.get("recording"):
                started = True
        print(f"recording for {seconds:g}s", file=sys.stderr, flush=True)
        await asyncio.sleep(seconds)
        await ws.send(json.dumps({"action": "stop"}))
        deadline = loop.time() + 120
        while session is None:
            remaining = deadline - loop.time()
            if remaining <= 0:
                raise SystemExit("the app did not report 'stopped' within 120s")
            msg = json.loads(await asyncio.wait_for(ws.recv(), timeout=remaining))
            if msg.get("type") == "error":
                raise SystemExit(f"the app reported an error while stopping: {msg.get('reason')}")
            if msg.get("type") == "stopped":
                session = msg.get("directory") or ""
    with open(out_path, "w", encoding="utf-8") as fh:
        fh.write(session)


asyncio.run(main())
PY
    session_dir="$(cat "$out_file")"
    if [[ -z "$session_dir" || ! -d "$session_dir" ]]; then
        echo "FAIL: the app reported no session folder after stop: '$session_dir'" >&2
        exit 1
    fi
    echo "Recorded session: $session_dir"
    wait_for_transcript "$session_dir" 0
}

run_transcription_stage() {
    if [[ "$RECORD" == "1" ]]; then
        run_record_stage
    else
        wait_for_transcript "$PLANTED_SESSION" 1
    fi
}

if [[ "$TRANSCRIBE" != "0" ]]; then
    prepare_transcription_home
    if [[ "$RECORD" == "1" ]]; then
        echo "Transcription stage: a real recording of ${SMOKE_RECORD_SECONDS:-10}s (SMOKE_RECORD=1); the first run shows permission prompts"
    else
        plant_session
        echo "Transcription stage: planted session $PLANTED_SESSION"
    fi
fi

# The recording gate waits for the first-start setup. This smoke records without a user, so it
# plants a completed state in the temporary HOME, next to the other prepared files.
mkdir -p "$APP_SUPPORT/data"
cat >"$APP_SUPPORT/data/first_start.json" <<'JSON'
{"privacy_version": 1, "privacy_accepted_at": "2026-01-01T00:00:00+00:00", "completed_at": "2026-01-01T00:00:00+00:00"}
JSON
chmod 600 "$APP_SUPPORT/data/first_start.json"

EXECUTABLES=("$WORK/OnCue.app/Contents/MacOS/"*)
EXE="${EXECUTABLES[0]}"
ARGS=()
if [[ "$SHELL_REQUIRED" == "1" ]]; then
    EXE="$WORK/OnCue.app/Contents/MacOS/OnCue"
    ARGS=(--shell)
fi
echo "Starting $EXE (port $PORT, HOME $WORK/home)"
env -i HOME="$WORK/home" PATH="/usr/bin:/bin:/usr/sbin:/sbin" PYTHONPATH="" \
    WS_HUB_PORT="$PORT" ONCUE_SERVER_PORT="$PORT" ONCUE_NO_BROWSER=1 \
    "$EXE" ${ARGS[@]+"${ARGS[@]}"} >"$WORK/app.log" 2>&1 &
PID=$!

deadline=$((SECONDS + TIMEOUT))
until curl -fsS -m 2 "http://127.0.0.1:$PORT/status" >"$WORK/status.json" 2>/dev/null; do
    if ! kill -0 "$PID" 2>/dev/null; then
        if [[ "$TRANSCRIBE" != "0" ]]; then app_died_during_transcription; fi
        echo "FAIL: app exited early" >&2; tail -n 30 "$WORK/app.log" >&2; diagnose_failure; exit 1
    fi
    ((SECONDS < deadline)) || { echo "FAIL: no /status within ${TIMEOUT}s" >&2; tail -n 30 "$WORK/app.log" >&2; diagnose_failure; exit 1; }
    sleep 1
done
if ! kill -0 "$PID" 2>/dev/null; then
    if [[ "$TRANSCRIBE" != "0" ]]; then app_died_during_transcription; fi
    echo "FAIL: app exited before /status was checked" >&2
    tail -n 30 "$WORK/app.log" >&2
    exit 1
fi
owned=0
for lp in $(listeners); do
    if is_app_process "$lp"; then owned=1; else echo "FAIL: port $PORT is held by pid $lp, not the launched app (pid $PID)" >&2; exit 1; fi
done
if ((!owned)); then
    # /status may have come from a process that died right after it, which is exactly what the
    # transcription crash looks like. Give the listener a moment, then name how the app ended
    # instead of a bare "nothing listens".
    waited=0
    while ((waited < 20)); do
        kill -0 "$PID" 2>/dev/null || break
        sleep 0.1
        waited=$((waited + 1))
        for lp in $(listeners); do
            if is_app_process "$lp"; then owned=1; break 2; fi
        done
    done
fi
if ((!owned)); then
    if ! kill -0 "$PID" 2>/dev/null; then
        if [[ "$TRANSCRIBE" != "0" ]]; then app_died_during_transcription; fi
        echo "FAIL: app exited before the checks: the listener is gone" >&2
        tail -n 30 "$WORK/app.log" >&2
        exit 1
    fi
    echo "FAIL: nothing owned by the launched app listens on port $PORT" >&2
    exit 1
fi
for key in phase pid coach silence_prompt; do
    grep -q "\"$key\"" "$WORK/status.json" || { echo "FAIL: /status has no $key: $(cat "$WORK/status.json")" >&2; exit 1; }
done
if [[ "$SHELL_REQUIRED" == "1" ]]; then
    check_shell_runtime "$WORK/status.json" "$PID" "$WORK/OnCue.app"
    curl -fsS -m 5 "http://127.0.0.1:$PORT/first-start" >"$WORK/first-start.html" \
        || { echo 'FAIL: first-start page not served' >&2; exit 1; }
fi
# One program, one port: a second listener of the app (an old notetaker port, say) is a failure.
app_ports() {
    local pid="" line
    lsof -nP -iTCP -sTCP:LISTEN -Fpn 2>/dev/null | while read -r line; do
        case "$line" in
            p*) pid="${line#p}" ;;
            n*) if is_app_process "$pid"; then echo "${line##*:}"; fi ;;
        esac
    done | sort -u
}
ports="$(app_ports | tr '\n' ' ')"
[[ "$ports" == "$PORT " ]] || { echo "FAIL: the app listens on ports ${ports}instead of only $PORT" >&2; exit 1; }

curl -fsS -m 5 "http://127.0.0.1:$PORT/" >"$WORK/start.html" || { echo "FAIL: start page not served" >&2; exit 1; }
grep -qi 'recorder' "$WORK/start.html" || { echo "FAIL: start page does not offer the notetaker" >&2; exit 1; }

if ! kill -0 "$PID" 2>/dev/null; then
    if [[ "$TRANSCRIBE" != "0" ]]; then app_died_during_transcription; fi
    echo "FAIL: app exited during the checks" >&2
    tail -n 30 "$WORK/app.log" >&2
    exit 1
fi

# The transcription stage: the app must survive a real transcription and write words. It runs
# while the app is still up, before the exit handler stops it.
if [[ "$TRANSCRIBE" != "0" ]]; then
    run_transcription_stage
fi

# Quitting is part of the smoke: PASS only for an app that exits on SIGTERM.
stop_app || exit 1

echo "PASS: $(cat "$WORK/status.json") ; start page $(wc -c <"$WORK/start.html") bytes ; $IMPORT_NOTE ; $TRANSCRIBE_NOTE ; app copy ran outside the repo"
