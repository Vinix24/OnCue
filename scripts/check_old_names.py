#!/usr/bin/env python3
"""Find the old product name in the git-tracked files, or in any directory with ``--tree``.

The report mode counts and exits 0. ``--strict`` exits 1 on any match that
``config/old_name_allowlist.yaml`` does not allow, and prints ``file:line``.
Exit code 2 means that the scan itself could not be done.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from collections import Counter
from fnmatch import fnmatchcase
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))

from rebrand import ROOT, decode, list_files  # noqa: E402

PATTERNS = {
    "SALES_COPILOT_": re.compile(r"SALES_COPILOT_"),
    "sales_copilot": re.compile(r"(?!SALES_COPILOT_)(?i:sales_copilot)"),
    "sales-copilot": re.compile(r"sales-copilot", re.IGNORECASE),
    "SalesCopilot": re.compile(r"salescopilot", re.IGNORECASE),
    "sales copilot": re.compile(r"sales copilot", re.IGNORECASE),
}
ALLOWLIST = ROOT / "config" / "old_name_allowlist.yaml"


def load_allowlist(path: Path) -> tuple[bool, list[tuple[str, str]]]:
    """Return (strict, [(path glob, pattern)]); raise ValueError on anything malformed."""
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(document, dict) or not isinstance(document.get("strict"), bool):
        raise ValueError(f"{path}: needs a boolean 'strict'")
    entries = document.get("allow")
    if not isinstance(entries, list):
        raise ValueError(f"{path}: needs a list 'allow'")
    allowed = []
    for entry in entries:
        values = [entry.get(key) for key in ("path", "pattern", "reason")] if isinstance(entry, dict) else []
        if len(values) != 3 or not all(isinstance(value, str) and value.strip() for value in values):
            raise ValueError(f"{path}: every entry needs a path, a pattern and a reason: {entry!r}")
        if values[1] != "*" and values[1] not in PATTERNS:
            raise ValueError(f"{path}: unknown pattern {values[1]!r}")
        allowed.append((values[0], values[1]))
    return document["strict"], allowed


def find_matches(root: Path, files: list[str]) -> tuple[list[tuple[str, int, str]], int]:
    """Return ([(file, line, pattern)], number of text files read)."""
    matches = []
    read = 0
    for rel in files:
        path = root / rel
        if path.is_symlink():
            data = os.fsencode(os.readlink(path))
        elif path.is_dir():  # a submodule: its files are not tracked here
            continue
        else:
            data = path.read_bytes()  # a listed file that cannot be read is an error
        if b"\0" in data:
            continue
        read += 1
        for number, line in enumerate(decode(data).split("\n"), 1):
            for name, pattern in PATTERNS.items():
                matches += [(rel, number, name)] * len(pattern.findall(line))
    return matches, read


def main(argv: list[str] | None = None, root: Path = ROOT, allowlist: Path = ALLOWLIST) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--tree", type=Path, help="scan every text file under this directory")
    parser.add_argument("--strict", action="store_true")
    args = parser.parse_args(argv)

    try:
        _, allowed = load_allowlist(allowlist)
        private = allowlist.with_name(f"{allowlist.stem}_private.yaml")
        if private.exists():  # absent in the public export; without it the check only gets stricter
            allowed += load_allowlist(private)[1]
        if args.tree:
            root = args.tree
            if (root / ".git").exists():
                raise ValueError(f"--tree is for a directory that is not a git checkout: {root}")
        elif not (root / ".git").exists():
            raise ValueError(f"not a git checkout, use --tree: {root}")
        matches, read = find_matches(root, list_files(root, untracked=False))
        if not read:
            raise ValueError(f"no text files to scan under {root}")
    except (OSError, ValueError, yaml.YAMLError, subprocess.CalledProcessError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2

    outside = [
        (rel, line, name)
        for rel, line, name in matches
        if not any(fnmatchcase(rel, glob) and pattern in ("*", name) for glob, pattern in allowed)
    ]
    if args.strict:
        for rel, line, name in outside:
            print(f"{rel}:{line}: {name}")
    print(f"scanned {read} text files: {len(matches)} matches, {len(outside)} outside the allowlist")
    groups = {
        "per pattern": lambda match: match[2],
        "per top-level directory": lambda match: match[0].split("/")[0] if "/" in match[0] else ".",
    }
    for title, key in groups.items():
        print(f"{title} (all / outside the allowlist):")
        remaining = Counter(map(key, outside))
        for label, count in sorted(Counter(map(key, matches)).items()):
            print(f"  {label}: {count} / {remaining[label]}")
    return 1 if args.strict and outside else 0


if __name__ == "__main__":
    sys.exit(main())
