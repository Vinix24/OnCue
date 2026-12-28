"""GATE 4 parity: docs the public export carries must only link to carried files.

``scripts/export_public.sh`` GATE 4 fails the export when ``README.md`` or a
top-level ``docs/*.md`` links to a relative path that does not resolve inside
the export tree. The gate only runs *inside* the export, so a link to a doc
that ``SUB_EXCLUDES`` keeps out of the snapshot (``docs/INDEX.md`` ->
``TTD.md`` after #438) broke main's export and ``scripts/build_dmg.sh`` without
CI noticing.

This test applies the same rule to the same file set: only the top-level docs
the export carries are checked, and ``SUB_EXCLUDES`` is read from the export
script itself rather than copied here. The public tree has no
``scripts/export_public.sh``, so there the real-doc test skips cleanly; the
link-rule test below runs against a synthetic tree everywhere.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
EXPORT_SCRIPT = ROOT / "scripts" / "export_public.sh"

# Same inline-link shape GATE 4 greps for: "](" ... ")".
INLINE_LINK = re.compile(r"\]\(([^)]+)\)")

# Targets GATE 4 skips: anchors, protocols and protocol-relative URLs.
SKIP_PREFIXES = ("#", "http://", "https://", "mailto:", "tel:", "ftp://", "//")


def _sub_excludes() -> set[str]:
    """The quoted literals inside the ``SUB_EXCLUDES=(...)`` array of the export script."""
    text = EXPORT_SCRIPT.read_text(encoding="utf-8")
    match = re.search(r"^SUB_EXCLUDES=\((.*?)^\)", text, re.MULTILINE | re.DOTALL)
    assert match, f"no SUB_EXCLUDES=(...) array found in {EXPORT_SCRIPT}"
    return set(re.findall(r'"([^"]*)"', match.group(1)))


def _is_under(rel: str, entry: str) -> bool:
    """True when ``rel`` is ``entry`` or lives inside directory ``entry``."""
    entry = entry.rstrip("/")
    return rel == entry or rel.startswith(entry + "/")


def _carried_doc_files(sub_excludes: set[str], root: Path = ROOT) -> list[Path]:
    """README.md plus the top-level docs/*.md files the export copies."""
    files = [root / "README.md", *sorted((root / "docs").glob("*.md"))]
    carried = []
    for path in files:
        if not path.is_file():
            continue
        rel = path.relative_to(root).as_posix()
        if any(_is_under(rel, entry) for entry in sub_excludes):
            continue
        carried.append(path)
    return carried


def _link_targets(line: str) -> list[str]:
    """Relative link targets on one line, following GATE 4's parsing."""
    targets = []
    for match in INLINE_LINK.finditer(line):
        inner = match.group(1).lstrip()
        target = inner.split(" ", 1)[0]  # drop an optional link title
        if not target or target.startswith(SKIP_PREFIXES) or "://" in target:
            continue
        target = target.split("#", 1)[0]
        if target:
            targets.append(target)
    return targets


def _link_violations(link_files: list[Path], sub_excludes: set[str], root: Path = ROOT) -> list[str]:
    """Every relative link that leaves the repo, hits SUB_EXCLUDES or is missing."""
    root = root.resolve()
    violations = []
    for path in link_files:
        if not path.is_file():
            continue
        file_rel = path.relative_to(root).as_posix()
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            for target in _link_targets(line):
                if target.startswith("/"):
                    candidate = Path(os.path.normpath(root / target.lstrip("/")))
                else:
                    candidate = Path(os.path.normpath(path.parent / target))
                try:
                    rel = candidate.resolve().relative_to(root).as_posix()
                except ValueError:
                    violations.append(f"{file_rel}:{number}: {target} -> resolves outside the repo")
                    continue
                excluded = next((entry for entry in sub_excludes if _is_under(rel, entry)), None)
                if excluded is not None:
                    violations.append(
                        f"{file_rel}:{number}: {target} -> {rel} is in SUB_EXCLUDES"
                        f" ({excluded}); the export never carries it"
                    )
                elif not candidate.exists():
                    violations.append(f"{file_rel}:{number}: {target} -> {rel} does not exist")
    return violations


@pytest.mark.skipif(
    not EXPORT_SCRIPT.is_file(),
    reason="public tree: no scripts/export_public.sh to read SUB_EXCLUDES from",
)
def test_exported_docs_link_only_to_files_the_export_carries() -> None:
    sub_excludes = _sub_excludes()
    assert "docs/TTD.md" in sub_excludes, (
        "docs/TTD.md is no longer in SUB_EXCLUDES; if the technical design ships "
        "publicly now, the INDEX row may come back -- update this test's premise."
    )
    violations = _link_violations(_carried_doc_files(sub_excludes), sub_excludes)
    assert not violations, "GATE 4 of scripts/export_public.sh would fail on these links:\n  " + "\n  ".join(violations)


def test_link_rule_flags_excluded_and_missing_targets(tmp_path: Path) -> None:
    """The rule is only useful if it fails; prove both failure classes on a fake tree."""
    (tmp_path / "docs" / "architecture").mkdir(parents=True)
    (tmp_path / "docs" / "ok.md").write_text("# ok\n", encoding="utf-8")
    (tmp_path / "docs" / "INDEX.md").write_text(
        "# Index\n"
        "[kept](ok.md)\n"
        "[private](TTD.md)\n"
        "[missing](gone.md)\n"
        "[private dir](architecture/design.md)\n"
        "[web](https://example.com/x.md)\n"
        "[anchor](#top)\n",
        encoding="utf-8",
    )
    links = [tmp_path / "docs" / "INDEX.md"]
    violations = _link_violations(links, {"docs/TTD.md", "docs/architecture"}, root=tmp_path)
    joined = "\n".join(violations)
    assert "docs/INDEX.md:2: ok.md" not in joined
    assert "docs/INDEX.md:3: TTD.md -> docs/TTD.md is in SUB_EXCLUDES" in joined
    assert "docs/INDEX.md:4: gone.md -> docs/gone.md does not exist" in joined
    assert "docs/INDEX.md:5: architecture/design.md -> docs/architecture/design.md" in joined
    assert len(violations) == 3, joined
