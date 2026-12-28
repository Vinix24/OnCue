#!/usr/bin/env python3
"""Rename the old product name to OnCue, deterministically.

``--apply`` moves ``src/sales_copilot`` to ``src/oncue`` and rewrites the files.
``--check`` changes nothing, prints ``file:line`` for everything still to rename and
exits 1 if there is any. Both print what stays behind, grouped by reason.
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OLD_PACKAGE = "src/sales_copilot"
NEW_PACKAGE = "src/oncue"
# The files that have to spell out the old names to do their job.
TOOL_FILES = frozenset(
    {
        "scripts/rebrand.py",
        "scripts/check_old_names.py",
        "config/old_name_allowlist.yaml",
        "tests/test_rebrand_tool.py",
        "tests/test_old_names.py",
    }
)

# One pattern, so a position is claimed once: leftmost wins, then the first alternative.
# Protected spans come first, then the mapping (longest first), then every other spelling.
PATTERN = re.compile(
    r"""
      (?P<keep_url>github\.com/Vinix24/sales-copilot[^\s"'`<>)\]]*)
    | (?P<keep_old_app>Start\ Sales\ Copilot\.app)
    | (?P<keep_database>sales_copilot_leads\w*)
    | (?P<keep_data_dir>(?<=[/\\'"`])SalesCopilot(?!\w|\.app))
    | (?P<keep_env>SALES_COPILOT_\w*)
    | (?P<prose>(?i:(?:live\ )?sales\ copilot))
    | (?P<project>live-sales-copilot)
    | (?P<package>sales_copilot)
    | (?P<script>
          (?<=bin/)sales-copilot(?![\w./-])
        | (?<![\w./-])sales-copilot(?=\ start\b|:\ command\ not\ found)
        | ^sales-copilot(?=\ *=\ *"sales_copilot\.)
      )
    | (?P<identifier>SalesCopilot)
    | (?P<unmapped>(?i:(?:live[ _-]?)?sales[ _-]?copilot))
    """,
    re.VERBOSE | re.MULTILINE,
)
REPLACEMENTS = {"prose": "OnCue", "project": "oncue", "package": "oncue", "script": "oncue", "identifier": "OnCue"}
KEEP_REASONS = {
    "keep_url": "protected: repository URL",
    "keep_old_app": "protected: name of the old app that the install cleanup removes",
    "keep_database": "protected: database name",
    "keep_data_dir": "protected: user data directory",
    "keep_env": "protected: environment variable name",
    "unmapped": "not in the mapping",
}


def excluded_reason(rel: str) -> str | None:
    parts = rel.split("/")
    if rel in TOOL_FILES:
        return "excluded: the rename tools and their tests"
    if rel in ("CHANGELOG.md", "THIRD_PARTY_LICENSES.md"):
        return f"excluded: {rel}"
    if parts[0] in ("daily-log", "claudedocs", "data") or parts[0].startswith(".vnx"):
        return f"excluded: {'.vnx*' if parts[0].startswith('.vnx') else parts[0] + '/'}"
    if parts[:2] == ["server", "license-worker"]:
        return "excluded: server/license-worker/"
    if "migrations" in parts[:-1] or rel.endswith(".sql"):
        return "excluded: migrations and SQL"
    if "vendor" in parts[:-1]:
        return "excluded: vendored code"
    return None


def git_env() -> dict[str, str]:
    """The environment without GIT_*: a hook exports GIT_DIR, which overrules ``git -C``."""
    return {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}


def list_files(root: Path, *, untracked: bool = True) -> list[str]:
    """Sorted relative paths: from git in a checkout, from the disk otherwise."""
    if (root / ".git").exists():
        command = ["git", "-C", str(root), "ls-files", "-z", "--cached"]
        if untracked:
            command += ["--others", "--exclude-standard"]
        output = subprocess.run(command, check=True, capture_output=True, env=git_env()).stdout
        return sorted({os.fsdecode(name) for name in output.split(b"\0") if name})

    def fail(error: OSError) -> None:
        raise error

    found = []
    for directory, subdirs, names in os.walk(root, onerror=fail):
        subdirs[:] = [name for name in subdirs if name != ".git"]
        links = [name for name in subdirs if os.path.islink(os.path.join(directory, name))]
        found += [(Path(directory) / name).relative_to(root).as_posix() for name in names + links]
    return sorted(found)


def decode(data: bytes) -> str:
    """Lossless: encoding the result with surrogateescape gives the same bytes."""
    return data.decode("utf-8", errors="surrogateescape")


def rewrite(text: str) -> str:
    return PATTERN.sub(lambda match: REPLACEMENTS.get(match.lastgroup, match.group()), text)


def apply(root: Path) -> int:
    files = list_files(root)
    if any(rel.startswith(OLD_PACKAGE + "/") and (root / rel).is_file() for rel in files):
        if (root / NEW_PACKAGE).exists():
            raise SystemExit(f"error: both {OLD_PACKAGE} and {NEW_PACKAGE} exist; nothing was changed")
        os.rename(root / OLD_PACKAGE, root / NEW_PACKAGE)
        # Map the list taken before the move: an ignore rule cannot drop a moved file.
        files = sorted(re.sub(f"^{OLD_PACKAGE}/", f"{NEW_PACKAGE}/", rel) for rel in files)
    changed = 0
    for rel in files:
        path = root / rel
        if excluded_reason(rel) or path.is_symlink() or not path.is_file():
            continue
        data = path.read_bytes()
        if b"\0" in data:
            continue
        new = rewrite(decode(data)).encode("utf-8", errors="surrogateescape")
        if new != data:
            temporary = path.with_name(path.name + ".rebrand-tmp")
            temporary.write_bytes(new)
            shutil.copymode(path, temporary)
            os.replace(temporary, path)
            changed += 1
    return changed


def scan(root: Path) -> tuple[list[tuple[str, int, str, str]], dict[str, Counter]]:
    """Return (still to rename as (file, line, rule, text), skipped as reason -> file -> count)."""
    pending = []
    skipped: dict[str, Counter] = defaultdict(Counter)
    files = list_files(root)
    if any(rel.startswith(OLD_PACKAGE + "/") and (root / rel).is_file() for rel in files):
        pending.append((OLD_PACKAGE, 0, "directory", OLD_PACKAGE))
    for rel in files:
        path = root / rel
        if path.is_symlink() or not path.is_file():
            continue
        data = path.read_bytes()
        reason = excluded_reason(rel) or ("binary file" if b"\0" in data else None)
        text = decode(data)
        for match in PATTERN.finditer(text):
            rule = match.lastgroup
            if reason or rule in KEEP_REASONS:
                skipped[reason or KEEP_REASONS[rule]][rel] += 1
            else:
                pending.append((rel, text.count("\n", 0, match.start()) + 1, rule, match.group()))
    return pending, skipped


def main(argv: list[str] | None = None, root: Path = ROOT) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--apply", action="store_true")
    mode.add_argument("--check", action="store_true")
    args = parser.parse_args(argv)

    if args.apply:
        print(f"rewrote {apply(root)} files")
    pending, skipped = scan(root)
    for rel, line, rule, text in pending:
        print(f"{rel}:{line}: {rule}: {text}")
    print(f"\nto rename: {len(pending)} matches in {len({item[0] for item in pending})} files")
    for rule, count in sorted(Counter(item[2] for item in pending).items()):
        print(f"  {rule}: {count}")
    print("\nskipped:")
    for reason, counts in sorted(skipped.items()):
        print(f"  {reason}: {sum(counts.values())} matches in {len(counts)} files")
        for rel, count in sorted(counts.items()):
            print(f"    {rel} ({count})")
    return 1 if args.check and pending else 0


if __name__ == "__main__":
    sys.exit(main())
