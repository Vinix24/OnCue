#!/usr/bin/env bash
# Build only from this packaging tree; stdout is the resulting executable path.
set -euo pipefail
[[ $# -eq 1 ]] || { echo 'usage: build_oncue_shell.sh <out_dir>' >&2; exit 1; }
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
mkdir -p "$1"
OUT="$(cd "$1" && pwd -P)"
swift build -c release --package-path "$ROOT/native/oncue-bar" --product OnCueBar >&2
BIN="$(swift build -c release --package-path "$ROOT/native/oncue-bar" --show-bin-path)/OnCueBar"
otool -L "$BIN" | awk 'NR > 1 { if ($1 !~ /^\/usr\/lib\// && $1 !~ /^\/System\/Library\//) exit 1 } END { if (NR < 2) exit 1 }' \
    || { echo 'shell has a non-system dependency or unreadable load commands' >&2; exit 1; }
cp "$BIN" "$OUT/OnCueBar"
echo "$OUT/OnCueBar"
