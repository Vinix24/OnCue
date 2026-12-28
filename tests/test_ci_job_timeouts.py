"""Every CI job must have an explicit time limit so a hang releases its runner."""

from pathlib import Path

import pytest
import yaml

CI_YML = Path(__file__).resolve().parents[1] / ".github/workflows/ci.yml"


@pytest.fixture(scope="module")
def jobs():
    jobs = yaml.safe_load(CI_YML.read_text())["jobs"]
    assert isinstance(jobs, dict) and jobs, "CI must define at least one job"
    return jobs


def test_every_ci_job_has_a_positive_integer_timeout(jobs):
    for name, job in jobs.items():
        timeout = job.get("timeout-minutes")
        assert type(timeout) is int and timeout > 0, (
            f"{name} must set a positive integer timeout-minutes, got {timeout!r}"
        )


def test_test_job_timeout_is_at_most_one_hour(jobs):
    timeout = jobs["test"]["timeout-minutes"]
    assert type(timeout) is int and 0 < timeout <= 60, (
        f"test job timeout-minutes must be between 1 and 60, got {timeout!r}"
    )


def test_export_job_runs_on_push_to_main_and_dispatch_never_on_pull_request(jobs):
    job = jobs["export"]
    condition = job["if"]
    assert "github.event_name == 'push'" in condition
    assert "github.ref == 'refs/heads/main'" in condition
    assert "github.event_name == 'workflow_dispatch'" in condition
    assert "pull_request" not in condition
    assert job["needs"] == "test"


def test_export_job_matches_the_test_job_runner_and_cleans_up(jobs):
    job, test = jobs["export"], jobs["test"]
    assert job["runs-on"] == test["runs-on"]
    assert job["env"]["EFFECTIVE_RUNNER"] == test["env"]["EFFECTIVE_RUNNER"]
    assert job["steps"][0]["with"]["submodules"] == "recursive"
    runs = [s.get("run", "") for s in job["steps"]]
    assert any(
        "scripts/export_public.sh" in r and "$RUNNER_TEMP/" in r for r in runs
    )
    last = job["steps"][-1]
    assert last.get("if") == "always() && steps.guard.outputs.present == 'true'"
    assert "rm -rf" in last["run"] and "$RUNNER_TEMP/" in last["run"]
    # Same venv setup as the test job, on both runner kinds.
    for name in ("Prepare cached venv (self-hosted)", "Install dependencies"):
        mine = [s for s in job["steps"] if s.get("name") == name]
        theirs = [s for s in test["steps"] if s.get("name") == name]
        assert len(mine) == 1 and len(theirs) == 1
        # The export job adds the guard to `if`; everything else is identical.
        assert {k: v for k, v in mine[0].items() if k != "if"} == {
            k: v for k, v in theirs[0].items() if k != "if"
        }


GUARD = "steps.guard.outputs.present == 'true'"


def test_export_job_ends_green_without_the_script(jobs):
    steps = jobs["export"]["steps"]
    guard = next(s for s in steps if s.get("id") == "guard")
    assert "[ -f scripts/export_public.sh ]" in guard["run"]
    assert "present=false" in guard["run"] and "exit" not in guard["run"]
    assert steps.index(guard) == 1  # right after checkout
    for step in steps:
        if step is guard or "actions/checkout" in step.get("uses", ""):
            continue
        assert GUARD in step.get("if", ""), f"{step.get('name') or step.get('uses')} is not guarded"


def test_gitleaks_is_installed_only_on_github_hosted_runners(jobs):
    steps = jobs["export"]["steps"]
    install = [s for s in steps if "brew install gitleaks" in s.get("run", "")]
    assert len(install) == 1
    assert "env.EFFECTIVE_RUNNER != 'self-hosted'" in install[0]["if"]
    export = next(i for i, s in enumerate(steps) if "export_public.sh" in s.get("run", "") and "-f " not in s["run"])
    assert steps.index(install[0]) < export
