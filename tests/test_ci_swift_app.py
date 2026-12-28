"""Both CI entry points must compile the macOS app as well as test its core."""

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
SWIFT_TEST = "swift test --package-path native/oncue-bar"
SWIFT_BUILD = "swift build --package-path native/oncue-bar --product OnCueBar"


def test_workflow_builds_app_after_swift_tests():
    workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    job = workflow["jobs"]["test"]
    steps = job["steps"]
    runs = [step.get("run") for step in steps]
    assert runs.count(SWIFT_TEST) == 1
    assert runs.count(SWIFT_BUILD) == 1
    assert runs.index(SWIFT_BUILD) == runs.index(SWIFT_TEST) + 1
    build = steps[runs.index(SWIFT_BUILD)]
    assert "if" not in build, "the app build must run for every successful Swift test run"
    assert "continue-on-error" not in build
    assert "continue-on-error" not in job


def test_local_ci_builds_app_after_swift_tests():
    lines = (ROOT / "scripts/ci.sh").read_text().splitlines()
    assert lines.count(SWIFT_TEST) == 1
    assert lines.count(SWIFT_BUILD) == 1
    test_index = lines.index(SWIFT_TEST)
    assert lines[test_index + 1] == SWIFT_BUILD
    assert "set -euo pipefail" in lines[:test_index], "a compile failure must abort the gate"
