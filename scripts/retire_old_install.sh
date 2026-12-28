#!/bin/bash
# Retires what the two-route build left behind (one-server plan 2.1 and 3.3 point 1):
# the old login item, its plist, the old run files and the old app bundle.
# Sourced by scripts/first-run.sh and scripts/install.sh. Needs ROOT_DIR; the apps
# directory is the first argument (default ~/Applications).

OLD_LOGIN_LABEL="nl.vnx.sales-copilot"

NEW_LOGIN_LABEL="nl.vincentvandeth.oncue"

# Writes the login item of the one server and loads it. Needs ROOT_DIR.
write_login_item() {
  local plist="$HOME/Library/LaunchAgents/$NEW_LOGIN_LABEL.plist"
  mkdir -p "$HOME/Library/LaunchAgents" "$ROOT_DIR/data/logs"
  cat > "$plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>$NEW_LOGIN_LABEL</string>
  <key>ProgramArguments</key>
  <array>
    <string>$ROOT_DIR/.venv/bin/python</string>
    <string>-m</string>
    <string>oncue</string>
    <string>--login</string>
  </array>
  <key>WorkingDirectory</key>
  <string>$ROOT_DIR</string>
  <key>RunAtLoad</key>
  <true/>
  <key>KeepAlive</key>
  <false/>
  <key>StandardOutPath</key>
  <string>$ROOT_DIR/data/logs/runtime.log</string>
  <key>StandardErrorPath</key>
  <string>$ROOT_DIR/data/logs/runtime.log</string>
</dict>
</plist>
EOF
  launchctl bootout "gui/$(id -u)/$NEW_LOGIN_LABEL" >/dev/null 2>&1 || true
  # The plist is on disk and loads at the next login; a failed load now is not fatal.
  launchctl bootstrap "gui/$(id -u)" "$plist" \
    || echo "Warning: could not load the OnCue login item now; it starts at your next login." >&2
}

# Boots out and removes the login item of the one server.
remove_login_item() {
  launchctl bootout "gui/$(id -u)/$NEW_LOGIN_LABEL" >/dev/null 2>&1 || true
  rm -f "$HOME/Library/LaunchAgents/$NEW_LOGIN_LABEL.plist"
}

# True only when the run file holds a pid that is provably gone. A file that cannot
# be read or has no numeric pid stays, because then nothing proves the route is dead.
_run_file_is_stale() {
  local pid
  pid="$(sed -n 's/.*"pid"[[:space:]]*:[[:space:]]*\([0-9][0-9]*\).*/\1/p' "$1" 2>/dev/null | head -n 1)"
  [[ -n "$pid" ]] || return 1
  ! kill -0 "$pid" 2>/dev/null
}

retire_old_install() {
  local apps_dir="${1:-$HOME/Applications}"
  local old_plist="$HOME/Library/LaunchAgents/$OLD_LOGIN_LABEL.plist"
  local retired=0
  local carried=0

  # A bootout of an agent that is not loaded fails; that is the normal case.
  launchctl bootout "gui/$(id -u)/$OLD_LOGIN_LABEL" >/dev/null 2>&1 || true
  if [[ -e "$old_plist" ]]; then
    # The old item is the earlier opt-in to autostart: it carries over, unless the
    # caller sets RETIRE_CARRY_OVER=0 (an explicit "no" to the autostart question).
    if [[ "${RETIRE_CARRY_OVER:-1}" != "0" ]]; then
      write_login_item
      carried=1
    fi
    rm -f "$old_plist"
    retired=1
  fi

  # A login item with the new label can still start the module from before the rename.
  # With RETIRE_CARRY_OVER=0 the caller writes or removes this item itself.
  local new_plist="$HOME/Library/LaunchAgents/$NEW_LOGIN_LABEL.plist"
  if [[ "${RETIRE_CARRY_OVER:-1}" != "0" && -e "$new_plist" ]] \
    && grep -q '<string>sales_copilot</string>' "$new_plist"; then
    write_login_item
  fi

  local route
  for route in notetaker copilot; do
    if [[ -e "$ROOT_DIR/data/run/$route.json" ]] && _run_file_is_stale "$ROOT_DIR/data/run/$route.json"; then
      rm -f "$ROOT_DIR/data/run/$route.json"
      retired=1
    fi
  done

  if [[ -d "$apps_dir/Start Sales Copilot.app" ]]; then
    rm -rf "$apps_dir/Start Sales Copilot.app"
    retired=1
  fi

  if [[ "$retired" -eq 1 ]]; then
    if [[ "$carried" -eq 1 ]]; then
      echo "Moved the old OnCue login item to the new one and removed the old run files. If the Dock still shows a tile for the old app, drag it away."
    else
      echo "Removed the old OnCue login item and run files. If the Dock still shows a tile for the old app, drag it away."
    fi
  fi
}
