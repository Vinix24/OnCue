#!/usr/bin/env bash
# Single source of truth for launching OnCue at the library. Both
# start-oncue.command and the "Start OnCue.app" AppleScript applet
# (scripts/launcher/build_app.sh) delegate here instead of keeping their own
# copy of the launch logic.
#
# Usage:
#   bash scripts/launcher/oncue-launch.sh
#
# Starts python -m oncue on WS_HUB_PORT (default 8760), or opens the library
# of the server already running from this install. Mode selection lives in the app.
#
# Repo-root resolution lets this run from a copy of the app that lives outside
# the repo: $ONCUE_REPO overrides everything (and must be valid if set), then
# the path relative to this script, then a path remembered in
# ~/.oncue/repo-path, then an interactive folder picker that remembers its
# answer for next time.
#
# Debugging port resolution without starting anything or touching any
# process: set ONCUE_LAUNCH_DRY_RUN=1. The script prints REPO_ROOT/PORT
# and exits before the port-ownership check.
set -euo pipefail

LAUNCHER_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_PATH_FILE="$HOME/.oncue/repo-path"
# Seams for tests; the defaults are the real values.
PID_DIR="${ONCUE_PID_DIR:-/tmp}"

# Messages come from the same catalog as the app (config/i18n/<language>.yaml, the
# "launcher:" section, or the section named in MSG_SECTION) in the language oncue-language.sh reports. Usage:
#   _msg <key> [name=value ...]    # fills the {name} placeholders
# MSG_ROOT is the install the language is read from; until the install is resolved
# it is $ONCUE_REPO when set, else the repo this script lives in.
MSG_ROOT=""
shopt -u patsub_replacement 2>/dev/null || true
_msg() {
    local key="$1" root lang catalog value="" pair name section
    shift
    root="${MSG_ROOT:-${ONCUE_REPO:-$(cd "$LAUNCHER_DIR/../.." && pwd)}}"
    lang="$(bash "$LAUNCHER_DIR/oncue-language.sh" "$root")"
    section="${MSG_SECTION:-launcher}"
    for catalog in "$root/config/i18n/$lang.yaml" "$LAUNCHER_DIR/../../config/i18n/$lang.yaml" \
        "$root/config/i18n/en.yaml" "$LAUNCHER_DIR/../../config/i18n/en.yaml"; do
        [[ -f "$catalog" ]] || continue
        value="$(awk -v key="$key" -v section="$section" '
            $0 == section ":" { in_section = 1; next }
            /^[^ #]/ { in_section = 0 }
            in_section && index($0, "  " key ": \"") == 1 {
                v = substr($0, length(key) + 6); sub(/"[ \t]*$/, "", v); print v; exit
            }' "$catalog")"
        [[ -n "$value" ]] && break
    done
    [[ -n "$value" ]] || value="$key"
    # Existing catalogs include a mode placeholder; the one server has no launch mode.
    value="${value// \{mode\}/}"
    for pair in "$@"; do
        name="${pair%%=*}"
        value="${value//\{$name\}/${pair#*=}}"
    done
    printf '%s' "$value"
}

if [[ "$#" -gt 0 ]]; then
    echo "Usage: bash scripts/launcher/oncue-launch.sh" >&2
    exit 1
fi

_has_markers() {
    local dir="$1"
    [[ -f "$dir/src/oncue/__main__.py" ]]
}

resolve_repo_root() {
    local candidate

    # An explicit override is authoritative: if it is set but invalid, fail
    # loudly instead of silently falling back to a different repo.
    if [[ -n "${ONCUE_REPO:-}" ]]; then
        candidate="${ONCUE_REPO%/}"
        if _has_markers "$candidate"; then
            printf '%s\n' "$candidate"
            return 0
        fi
        echo "$(_msg invalid_install_env path="$candidate")" >&2
        return 1
    fi

    candidate="$(cd "$LAUNCHER_DIR/../.." && pwd)"
    if _has_markers "$candidate"; then
        printf '%s\n' "$candidate"
        return 0
    fi

    if [[ -f "$REPO_PATH_FILE" ]]; then
        candidate="$(<"$REPO_PATH_FILE")"
        candidate="${candidate%/}"
        if _has_markers "$candidate"; then
            printf '%s\n' "$candidate"
            return 0
        fi
        echo "$(_msg invalid_saved_path path="$candidate" file="$REPO_PATH_FILE")" >&2
    fi

    candidate="$(osascript -e "POSIX path of (choose folder with prompt \"$(_msg folder_prompt)\")" 2>/dev/null)" || true
    candidate="${candidate%/}"
    if [[ -z "$candidate" ]]; then
        echo "$(_msg no_folder_selected)" >&2
        return 1
    fi
    if ! _has_markers "$candidate"; then
        echo "$(_msg invalid_install_chosen path="$candidate")" >&2
        return 1
    fi
    mkdir -p "$(dirname "$REPO_PATH_FILE")"
    printf '%s\n' "$candidate" > "$REPO_PATH_FILE"
    printf '%s\n' "$candidate"
    return 0
}

REPO_ROOT="$(resolve_repo_root)" || exit 1
MSG_ROOT="$REPO_ROOT"

if [[ ! -x "$REPO_ROOT/.venv/bin/python" ]]; then
    echo "$(_msg venv_missing path="$REPO_ROOT")" >&2
    exit 1
fi

cd "$REPO_ROOT"

# Canonical (symlink-resolved) repo path, used to compare against process cwds
# reported by lsof — those are already resolved, so REPO_ROOT (a logical `cd
# && pwd` path) must be normalized the same way before comparing.
_canon_dir() {
    (cd "$1" 2>/dev/null && pwd -P) 2>/dev/null || true
}

REPO_ROOT_CANON="$(_canon_dir "$REPO_ROOT")"

# The dashboard port is application config, not launcher config: the app
# reads WS_HUB_PORT from .env (src/oncue/core/config.py), so the
# launcher must resolve it the same way instead of assuming 8760. Only the
# single matching line is read — the file is never sourced, since it can
# contain secrets that must not end up in this script's (or the browser
# open's) environment.
_env_value() {
    local key="$1" env_file="$REPO_ROOT/.env" line value
    if [[ -f "$env_file" ]]; then
        line="$(grep -E "^${key}=" "$env_file" 2>/dev/null | tail -n1 || true)"
        if [[ -n "$line" ]]; then
            value="${line#"${key}="}"
            value="${value%%#*}"          # strip inline comment
            value="${value%\"}"; value="${value#\"}"
            value="${value%\'}"; value="${value#\'}"
            printf '%s' "$value" | tr -d '[:space:]'
        fi
    fi
}

resolve_dashboard_port() {
    local value
    value="$(_env_value WS_HUB_PORT)"
    if [[ "$value" =~ ^[0-9]+$ ]]; then
        printf '%s\n' "$value"
    else
        printf '8760\n'
    fi
}

DASHBOARD_PORT="$(resolve_dashboard_port)"

PORT="$DASHBOARD_PORT"

if [[ "${ONCUE_LAUNCH_DRY_RUN:-0}" == "1" ]]; then
    echo "REPO_ROOT=$REPO_ROOT"
    echo "PORT=$PORT"
    exit 0
fi

# Working directory of a PID, as reported by lsof (already symlink-resolved).
_pid_cwd() {
    local pid="$1"
    lsof -a -p "$pid" -d cwd -Fn 2>/dev/null | awk '/^n/{print substr($0,2); exit}'
}

_pid_owns_port() {
    lsof -a -p "$1" -nP -iTCP:"$2" -sTCP:LISTEN >/dev/null 2>&1
}

# Reuse the existing port-ownership check before opening a running server.
# A listener from another checkout or with unknown ownership still blocks startup.
# The server keeps its existing instance lock to prevent concurrent starts.
PORT_PIDS=()
while IFS= read -r _port_pid; do
    [[ -n "$_port_pid" ]] && PORT_PIDS+=("$_port_pid")
done < <(lsof -t -nP -iTCP:"$PORT" -sTCP:LISTEN 2>/dev/null || true)

if [[ "${#PORT_PIDS[@]}" -gt 0 ]]; then
    FOREIGN=0
    for pid in "${PORT_PIDS[@]}"; do
        owner_cwd="$(_pid_cwd "$pid")"
        if [[ -z "$owner_cwd" ]]; then
            FOREIGN=1
            echo "$(_msg cwd_unknown pid="$pid" port="$PORT")" >&2
            continue
        fi
        if [[ "$(_canon_dir "$owner_cwd")" != "$REPO_ROOT_CANON" ]]; then
            FOREIGN=1
            echo "$(_msg port_other_folder port="$PORT" pid="$pid" cwd="$owner_cwd")" >&2
        fi
    done

    if [[ "$FOREIGN" -eq 1 ]]; then
        echo "$(_msg resolve_manually)" >&2
        exit 1
    fi

    open "http://127.0.0.1:${PORT}/"
    exit 0
fi

mkdir -p data/logs
LOG_FILE="data/logs/launcher-server.log"
PID_FILE="$PID_DIR/oncue-launcher-server.pid"

# The launcher manages its own browser tabs below, so tell the server not to open one itself
# (main() opens the front door by default for direct runs).
export ONCUE_NO_BROWSER=1
nohup .venv/bin/python -m oncue > "$LOG_FILE" 2>&1 &
SERVER_PID=$!
echo "$SERVER_PID" > "$PID_FILE"

# Readiness means our own server owns the port — not merely that something
# does. A stale/foreign listener on $PORT would otherwise make this loop
# report success for a server that never started (see launcher findings).
_server_owns_port() {
    local port="$1"

    if _pid_owns_port "$SERVER_PID" "$port"; then
        return 0
    fi

    # uvicorn runs single-process here (no `workers=`), but check direct
    # children too in case that ever changes.
    local child
    for child in $(pgrep -P "$SERVER_PID" 2>/dev/null || true); do
        if _pid_owns_port "$child" "$port"; then
            return 0
        fi
    done

    # Second-best signal if the PID/port intersection above is ever
    # inconclusive: does whoever holds the port share our repo's cwd?
    local owner_pid owner_cwd
    for owner_pid in $(lsof -t -nP -iTCP:"$port" -sTCP:LISTEN 2>/dev/null || true); do
        owner_cwd="$(_pid_cwd "$owner_pid")"
        if [[ -n "$owner_cwd" && "$(_canon_dir "$owner_cwd")" == "$REPO_ROOT_CANON" ]]; then
            return 0
        fi
    done

    return 1
}

READY=0
for _ in $(seq 1 30); do
    if ! kill -0 "$SERVER_PID" 2>/dev/null; then
        echo "$(_msg server_stopped log="$REPO_ROOT/$LOG_FILE")" >&2
        exit 1
    fi
    if _server_owns_port "$PORT"; then
        READY=1
        break
    fi
    sleep 1
done

if [[ "$READY" -ne 1 ]]; then
    echo "$(_msg server_timeout log="$REPO_ROOT/$LOG_FILE")" >&2
    exit 1
fi

# python -m oncue supervises the recording bar and reads BAR_HOTKEY itself.
open "http://127.0.0.1:${PORT}/"

echo "$(_msg started pid="$SERVER_PID" port="$PORT" log="$REPO_ROOT/$LOG_FILE")"
