"""scripts/build_dmg.sh --dry-run-plan: mode selection and the local test build, without building."""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
SCRIPT = REPO / "scripts" / "build_dmg.sh"
VERSION = re.search(r'^version\s*=\s*"([^"]+)"', (REPO / "pyproject.toml").read_text(), re.M).group(1)
CERT = "Developer ID Application: Test (TEAMID123)"
PROFILE = "oncue-notary"


def _plan(
    tmp_path: Path,
    *args: str,
    cert: str | None = None,
    profile: str | None = None,
    skip_smoke: bool = False,
):
    env = dict(os.environ)
    # The developer's shell may carry these; the test decides the mode.
    for name in ("CERT_ID", "NOTARY_PROFILE"):
        env.pop(f"ONCUE_{name}", None)
        env.pop(f"SALES_COPILOT_{name}", None)
    env.pop("ONCUE_SKIP_SMOKE", None)
    if cert is not None:
        env["ONCUE_CERT_ID"] = cert
    if profile is not None:
        env["ONCUE_NOTARY_PROFILE"] = profile
    if skip_smoke:
        env["ONCUE_SKIP_SMOKE"] = "1"
    return subprocess.run(
        ["bash", str(SCRIPT), "--dry-run-plan", "--out", str(tmp_path / "out"), *args],
        env=env,
        capture_output=True,
        text=True,
    )


def _field(stdout: str, name: str) -> str:
    line = next(ln for ln in stdout.splitlines() if ln.startswith(f"{name}: "))
    return line.split(": ", 1)[1]


def test_local_test_without_cert_refuses(tmp_path):
    r = _plan(tmp_path, "--local-test")
    assert r.returncode != 0
    assert "ONCUE_CERT_ID" in r.stderr
    assert "Hardened Runtime" in r.stderr
    # Refused before the plan: no mode is printed and no build step is planned.
    assert "mode:" not in r.stdout


def test_local_test_with_cert_plans_signed_smoke_tested_unsigned_dmg(tmp_path):
    r = _plan(tmp_path, "--local-test", cert=CERT)
    assert r.returncode == 0, r.stderr
    assert _field(r.stdout, "mode") == "local-test"
    assert _field(r.stdout, "dmg") == str(tmp_path / "out" / f"OnCue-{VERSION}-arm64-local-test.dmg")
    assert "Developer ID" in _field(r.stdout, "sign")
    assert "sign_app.py" in _field(r.stdout, "sign")
    assert "codesign --verify --strict" in _field(r.stdout, "verify")
    assert "smoke_app.sh" in _field(r.stdout, "smoke")
    assert "transcription" in _field(r.stdout, "smoke")
    assert _field(r.stdout, "dmg-sign") == "no"
    assert _field(r.stdout, "notarize") == "no"
    assert _field(r.stdout, "staple") == "no"


def test_local_test_refuses_to_skip_the_smoke(tmp_path):
    # The mode is defined as signed and smoke-tested; a skipped smoke would make the final line false.
    r = _plan(tmp_path, "--local-test", cert=CERT, skip_smoke=True)
    assert r.returncode != 0
    assert "ONCUE_SKIP_SMOKE" in r.stderr
    assert "mode:" not in r.stdout


def test_local_test_ignores_the_notary_profile(tmp_path):
    r = _plan(tmp_path, "--local-test", cert=CERT, profile=PROFILE)
    assert r.returncode == 0, r.stderr
    assert _field(r.stdout, "mode") == "local-test"
    assert _field(r.stdout, "notarize") == "no"
    assert "ONCUE_NOTARY_PROFILE is ignored" in r.stderr


def test_release_mode_with_cert_and_profile_plans_full_path(tmp_path):
    r = _plan(tmp_path, cert=CERT, profile=PROFILE)
    assert r.returncode == 0, r.stderr
    assert _field(r.stdout, "mode") == "release"
    assert _field(r.stdout, "dmg") == str(tmp_path / "out" / f"OnCue-{VERSION}-arm64.dmg")
    assert "Developer ID" in _field(r.stdout, "sign")
    assert _field(r.stdout, "dmg-sign") == "yes"
    assert _field(r.stdout, "notarize") == "yes"
    assert _field(r.stdout, "staple") == "yes"


def test_release_plan_shows_a_skipped_smoke(tmp_path):
    r = _plan(tmp_path, cert=CERT, profile=PROFILE, skip_smoke=True)
    assert r.returncode == 0, r.stderr
    assert _field(r.stdout, "smoke").startswith("SKIPPED")


def test_cert_without_profile_still_refuses_without_local_test(tmp_path):
    r = _plan(tmp_path, cert=CERT)
    assert r.returncode != 0
    assert "ONCUE_NOTARY_PROFILE" in r.stderr
    assert "mode:" not in r.stdout


def test_adhoc_mode_uses_inside_out_signing(tmp_path):
    r = _plan(tmp_path)
    assert r.returncode == 0, r.stderr
    assert _field(r.stdout, "mode") == "ad-hoc"
    assert _field(r.stdout, "dmg") == str(tmp_path / "out" / f"OnCue-{VERSION}-arm64.dmg")
    assert "ad-hoc inside-out via scripts/sign_app.py" in _field(r.stdout, "sign")
    assert "--deep" not in r.stdout
    assert "codesign --verify --strict" in _field(r.stdout, "verify")
    assert _field(r.stdout, "dmg-sign") == "no"
    assert _field(r.stdout, "notarize") == "no"
    assert _field(r.stdout, "staple") == "no"


def test_plan_without_a_readable_version_refuses(tmp_path):
    # No pyproject.toml: the plan must not invent a .dmg name it cannot verify.
    r = _plan(tmp_path, "--source", str(tmp_path / "no-export"), cert=CERT, profile=PROFILE)
    assert r.returncode != 0
    assert "no version" in r.stderr
    assert "dmg:" not in r.stdout


def test_unknown_argument_still_refused(tmp_path):
    r = _plan(tmp_path, "--bogus")
    assert r.returncode != 0
    assert "unknown argument" in r.stderr


@pytest.mark.parametrize("mode", ["ad-hoc", "local-test", "release"])
def test_shell_build_precedes_gate_and_cannot_take_prebuilt_shell(tmp_path, mode):
    args = ("--local-test",) if mode == "local-test" else ()
    result = _plan(
        tmp_path, *args, cert=CERT if mode != "ad-hoc" else None, profile=PROFILE if mode == "release" else None
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.index("build_oncue_shell.sh") < result.stdout.index("gate:")
    assert "assemble_shell_app.py" in result.stdout and "SMOKE_REQUIRE_SHELL=1" in result.stdout
    source = SCRIPT.read_text()
    assert source.index('bash "$SOURCE/scripts/build_oncue_shell.sh"') < source.index("# 4. Bundle gate")
    assert 'python3 "$SOURCE/scripts/assemble_shell_app.py" "$APP" "$SHELL_BINARY"' in source
    assert "ONCUE_SHELL_APP" not in source and "embed_bar.py" not in source
    assert "--deep" not in source and not (REPO / "scripts/embed_bar.py").exists()
    assert _plan(tmp_path, "--shell-binary", "/prebuilt").returncode != 0
