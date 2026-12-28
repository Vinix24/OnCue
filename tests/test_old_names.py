"""scripts/check_old_names.py on the repository and on a fixture directory."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import check_old_names  # noqa: E402

STRICT, _ = check_old_names.load_allowlist(check_old_names.ALLOWLIST)
needs_checkout = pytest.mark.skipif(not (ROOT / ".git").exists(), reason="not a git checkout")


@needs_checkout
def test_report_on_the_repository_returns_counts(capsys: pytest.CaptureFixture) -> None:
    assert check_old_names.main([]) == 0
    output = capsys.readouterr().out
    assert output.startswith("scanned ")
    assert "per pattern" in output and "per top-level directory" in output


@needs_checkout
@pytest.mark.skipif(not STRICT, reason="config/old_name_allowlist.yaml is not strict")
def test_repository_has_no_old_names_outside_the_allowlist() -> None:
    assert check_old_names.main(["--strict"]) == 0


def allowlist(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "allow.yaml"
    path.write_text(text)
    return path


def test_tree_mode(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    tree = tmp_path / "tree"
    (tree / "app").mkdir(parents=True)
    (tree / "app/a.py").write_text("ok\nSALES_COPILOT_X sales_copilot X-Sales-Copilot SalesCopilot SALES COPILOT\n")
    (tree / "allowed.md").write_text("sales-copilot\n")
    (tree / "blob.bin").write_bytes(b"\0sales_copilot")
    rules = allowlist(
        tmp_path, "strict: false\nallow:\n  - {path: allowed.md, pattern: sales-copilot, reason: history}\n"
    )
    arguments = ["--tree", str(tree)]

    assert check_old_names.main(arguments, allowlist=rules) == 0
    report = capsys.readouterr().out
    assert "scanned 2 text files: 6 matches, 5 outside the allowlist" in report
    assert "  sales-copilot: 2 / 1" in report
    assert "  app: 5 / 5" in report

    assert check_old_names.main([*arguments, "--strict"], allowlist=rules) == 1
    strict = capsys.readouterr().out
    for name in check_old_names.PATTERNS:
        assert f"app/a.py:2: {name}\n" in strict
    assert "allowed.md:1" not in strict and "blob.bin" not in strict

    (tree / "app/a.py").write_text("clean\n")
    assert check_old_names.main([*arguments, "--strict"], allowlist=rules) == 0


@pytest.mark.parametrize(
    "text",
    [
        "",
        "allow: []\n",
        "strict: yes please\nallow: []\n",
        "strict: false\n",
        "strict: false\nallow:\n  - {path: a, pattern: '*'}\n",
        "strict: false\nallow:\n  - {path: a, pattern: other, reason: r}\n",
        "strict: [\n",
    ],
)
def test_a_malformed_allowlist_is_an_error(tmp_path: Path, text: str) -> None:
    (tmp_path / "a.txt").write_text("clean\n")
    assert check_old_names.main(["--tree", str(tmp_path)], allowlist=allowlist(tmp_path, text)) == 2


def test_the_private_allowlist_is_added_only_when_it_exists(tmp_path: Path) -> None:
    tree = tmp_path / "tree"
    tree.mkdir()
    (tree / "notes.md").write_text("sales-copilot\n")
    rules = allowlist(tmp_path, "strict: true\nallow: []\n")
    arguments = ["--tree", str(tree), "--strict"]
    private = tmp_path / "allow_private.yaml"

    assert check_old_names.main(arguments, allowlist=rules) == 1
    private.write_text("strict: true\nallow:\n  - {path: notes.md, pattern: '*', reason: r}\n")
    assert check_old_names.main(arguments, allowlist=rules) == 0
    private.write_text("strict: [\n")
    assert check_old_names.main(arguments, allowlist=rules) == 2
    private.unlink()
    private.mkdir()  # present but unreadable
    assert check_old_names.main(arguments, allowlist=rules) == 2


def test_a_scan_that_cannot_run_is_an_error(tmp_path: Path) -> None:
    rules = allowlist(tmp_path, "strict: false\nallow: []\n")
    empty = tmp_path / "empty"
    empty.mkdir()
    for tree in (empty, tmp_path / "missing"):
        assert check_old_names.main(["--tree", str(tree), "--strict"], allowlist=rules) == 2
    assert check_old_names.main(["--strict"], root=empty, allowlist=rules) == 2
