"""sign_app: signing order, notarization status handling and the profile refusal, with the command seam mocked."""

from __future__ import annotations

import importlib.util
import json
import os
import plistlib
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
_SPEC = importlib.util.spec_from_file_location("sign_app", ROOT / "scripts" / "sign_app.py")
sa = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(sa)


def macho(filetype: int) -> bytes:
    """A 64-bit little-endian Mach-O header with the given file type (2 = MH_EXECUTE, 6 = MH_DYLIB, 8 = MH_BUNDLE)."""
    return (
        b"\xcf\xfa\xed\xfe"
        + (0x0100000C).to_bytes(4, "little")
        + (0).to_bytes(4, "little")
        + filetype.to_bytes(4, "little")
        + b"\0" * 12
    )


MH_EXECUTE, MH_DYLIB, MH_BUNDLE = 2, 6, 8
MACHO = macho(MH_EXECUTE)


class Recorder:
    def __init__(self, replies=None):
        self.cmds: list[list[str]] = []
        self.replies = replies or {}

    def __call__(self, cmd):
        self.cmds.append(cmd)
        for key, (rc, out) in self.replies.items():
            if key in " ".join(cmd):
                return subprocess.CompletedProcess(cmd, rc, out, "")
        return subprocess.CompletedProcess(cmd, 0, "", "")


@pytest.fixture()
def app(tmp_path):
    a = tmp_path / "OnCue.app"
    for rel in [
        "Contents/MacOS/OnCue",
        "Contents/Resources/bin/audiotee",
        "Contents/Resources/lib/python3.12/lib-dynload/x.so",
        "Contents/Frameworks/Python.framework/Versions/3.12/Python",
        "Contents/Frameworks/libz.dylib",
    ]:
        f = a / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        kind = MH_DYLIB if rel.endswith((".dylib", "Python")) else MH_BUNDLE if rel.endswith(".so") else MH_EXECUTE
        f.write_bytes(macho(kind))
    (a / "Contents/Resources/readme.txt").write_text("text")
    os.symlink("OnCue", a / "Contents/MacOS/link")
    return a


@pytest.fixture()
def ent(tmp_path):
    p = tmp_path / "e.entitlements"
    p.write_text("<plist/>")
    return p


def _signed(rec):
    return [c[-1] for c in rec.cmds if c[0] == "codesign"]


def test_signing_is_inside_out_and_app_last(app, ent):
    rec = Recorder()
    sa.sign_app(app, "ID", ent, rec)
    signed = [Path(p) for p in _signed(rec)]
    rel = [p.relative_to(app).as_posix() if p != app else "." for p in signed]
    assert rel[-1] == "."
    assert rel[-2] == "Contents/Frameworks/Python.framework"
    files = rel[:-2]
    assert sorted(files) == sorted(
        [
            "Contents/MacOS/OnCue",
            "Contents/Resources/bin/audiotee",
            "Contents/Resources/lib/python3.12/lib-dynload/x.so",
            "Contents/Frameworks/Python.framework/Versions/3.12/Python",
            "Contents/Frameworks/libz.dylib",
        ]
    )
    depths = [len(Path(f).parts) for f in files]
    assert depths == sorted(depths, reverse=True)
    assert "Contents/MacOS/link" not in rel and "Contents/Resources/readme.txt" not in rel


def test_hardened_runtime_timestamp_and_never_deep(app, ent):
    rec = Recorder()
    sa.sign_app(app, "ID", ent, rec)
    for cmd in rec.cmds:
        assert "--deep" not in cmd
        assert cmd[:7] == ["codesign", "--force", "--options", "runtime", "--timestamp", "--sign", "ID"]
    with_ent = {Path(c[-1]).name for c in rec.cmds if "--entitlements" in c}
    assert {"OnCue", "audiotee", "OnCue.app"} <= with_ent
    assert not ({"x.so", "libz.dylib", "Python.framework"} & with_ent)


def test_codesign_failure_stops_signing(app, ent):
    rec = Recorder({"codesign": (1, "")})
    with pytest.raises(sa.SigningError):
        sa.sign_app(app, "ID", ent, rec)
    assert len(rec.cmds) == 1


def test_missing_entitlements_file_signs_nothing(app, tmp_path):
    rec = Recorder()
    with pytest.raises(sa.SigningError):
        sa.sign_app(app, "ID", tmp_path / "nope", rec)
    assert rec.cmds == []


def test_dmg_without_profile_is_refused_before_signing(tmp_path):
    rec = Recorder()
    with pytest.raises(sa.SigningError, match="NOTARY_PROFILE"):
        sa.sign_and_notarize_dmg(tmp_path / "a.dmg", "ID", "", rec)
    assert rec.cmds == []


def test_build_script_refuses_cert_without_profile(tmp_path):
    env = {k: v for k, v in os.environ.items() if not k.startswith("SALES_COPILOT_")}
    env["SALES_COPILOT_CERT_ID"] = "Developer ID Application: X (TEAM)"
    r = subprocess.run(
        ["bash", str(ROOT / "scripts" / "build_dmg.sh"), "--out", str(tmp_path)],
        env=env,
        capture_output=True,
        text=True,
    )
    assert r.returncode != 0 and "ONCUE_NOTARY_PROFILE" in r.stderr


def test_no_password_route_left_in_build_files():
    for name in ("build_dmg.sh", "sign_app.py"):
        assert "NOTARY_KEY" not in (ROOT / "scripts" / name).read_text()


def _submit(status, rc=0):
    return {"submit": (rc, json.dumps({"id": "abc-1", "status": status}))}


def test_accepted_returns_id():
    assert sa.notarize(Path("a.dmg"), "prof", Recorder(_submit("Accepted")), "5m") == "abc-1"


@pytest.mark.parametrize("status", ["Invalid", "Rejected", "accepted", "Weird"])
def test_other_status_fails_and_prints_log(status, capsys):
    rec = Recorder({**_submit(status), "notarytool log": (0, "the log")})
    with pytest.raises(sa.SigningError, match="not Accepted"):
        sa.notarize(Path("a.dmg"), "prof", rec, "5m")
    assert any("log" in c and "abc-1" in c for c in rec.cmds)
    assert "the log" in capsys.readouterr().out


class Poller:
    """A runner whose notarytool info answers come from a script, one per poll."""

    def __init__(self, submit_status, polls, submit_rc=1):
        self.cmds: list[list[str]] = []
        self.polls = list(polls)
        self.submit = (submit_rc, json.dumps({"id": "abc-1", "status": submit_status}))
        self.sleeps: list[float] = []

    def sleep(self, seconds):
        self.sleeps.append(seconds)

    def __call__(self, cmd):
        self.cmds.append(cmd)
        joined = " ".join(cmd)
        if "notarytool submit" in joined:
            rc, out = self.submit
            return subprocess.CompletedProcess(cmd, rc, out, "")
        if "notarytool info" in joined:
            rc, out = self.polls.pop(0) if self.polls else (0, json.dumps({"id": "abc-1", "status": "In Progress"}))
            return subprocess.CompletedProcess(cmd, rc, out, "")
        if "notarytool log" in joined:
            return subprocess.CompletedProcess(cmd, 0, "the log", "")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    def info_calls(self):
        return [c for c in self.cmds if "notarytool info" in " ".join(c)]


def _status(status, rc=0):
    return rc, json.dumps({"id": "abc-1", "status": status})


@pytest.mark.parametrize("submit_status", ["In Progress", ""])
def test_timed_out_wait_polls_until_accepted_and_staples(submit_status, tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("ONCUE_NOTARY_POLL_SECONDS", "300")
    monkeypatch.setenv("ONCUE_NOTARY_MAX_WAIT", "4h")
    rec = Poller(submit_status, [_status("In Progress"), _status("In Progress"), _status("Accepted")])
    assert sa.sign_and_notarize_dmg(tmp_path / "a.dmg", "ID", "prof", rec, sleep=rec.sleep) == "abc-1"
    assert len(rec.info_calls()) == 3
    assert rec.sleeps == [300, 300, 300]
    assert rec.cmds[-1][:3] == ["xcrun", "stapler", "staple"]
    out = capsys.readouterr().out
    assert out.count("notarization abc-1:") == 3
    assert "5m00s" in out and "15m00s" in out
    assert len([c for c in rec.cmds if "notarytool submit" in " ".join(c)]) == 1


def test_poll_interval_and_max_wait_come_from_the_env(monkeypatch):
    monkeypatch.setenv("ONCUE_NOTARY_POLL_SECONDS", "7")
    monkeypatch.setenv("ONCUE_NOTARY_MAX_WAIT", "20s")
    rec = Poller("In Progress", [])
    with pytest.raises(sa.SigningError) as err:
        sa.notarize(Path("a.dmg"), "prof", rec, "5m", sleep=rec.sleep)
    assert rec.sleeps == [7, 7, 6]
    assert len(rec.info_calls()) == 3
    assert "abc-1" in str(err.value)
    assert "xcrun notarytool info abc-1 --keychain-profile prof" in str(err.value)
    assert "0m20s" in str(err.value)


def test_never_final_within_max_wait_raises_with_id_and_command(monkeypatch):
    monkeypatch.setenv("ONCUE_NOTARY_POLL_SECONDS", "300")
    monkeypatch.setenv("ONCUE_NOTARY_MAX_WAIT", "10m")
    rec = Poller("In Progress", [])
    with pytest.raises(sa.SigningError, match="abc-1.*xcrun notarytool info abc-1 --keychain-profile prof"):
        sa.notarize(Path("a.dmg"), "prof", rec, "5m", sleep=rec.sleep)
    assert rec.sleeps == [300.0, 300.0]


@pytest.mark.parametrize("final", ["Invalid", "Rejected"])
def test_poll_final_failure_raises_and_fetches_the_log(final, capsys, monkeypatch):
    monkeypatch.setenv("ONCUE_NOTARY_POLL_SECONDS", "300")
    monkeypatch.setenv("ONCUE_NOTARY_MAX_WAIT", "4h")
    rec = Poller("In Progress", [_status("In Progress"), _status(final)])
    with pytest.raises(sa.SigningError, match=f"abc-1.*'{final}', not Accepted"):
        sa.notarize(Path("a.dmg"), "prof", rec, "5m", sleep=rec.sleep)
    assert any("notarytool log" in " ".join(c) and "abc-1" in c for c in rec.cmds)
    assert "the log" in capsys.readouterr().out
    assert rec.cmds[-1][:3] == ["xcrun", "notarytool", "log"]


@pytest.mark.parametrize(
    "answer,fragment", [(_status("Accepted", rc=1), "Accepted"), ((0, "not json"), "status unreadable")]
)
def test_accepted_info_with_a_bad_answer_is_not_accepted(answer, fragment, capsys, monkeypatch):
    monkeypatch.setenv("ONCUE_NOTARY_POLL_SECONDS", "300")
    monkeypatch.setenv("ONCUE_NOTARY_MAX_WAIT", "10m")
    rec = Poller("In Progress", [answer])
    with pytest.raises(sa.SigningError, match="abc-1.*xcrun notarytool info"):
        sa.notarize(Path("a.dmg"), "prof", rec, "5m", sleep=rec.sleep)
    assert not any("stapler" in c for c in rec.cmds)
    assert f"{fragment} after" in capsys.readouterr().out


@pytest.mark.parametrize(
    "name,value",
    [
        ("ONCUE_NOTARY_POLL_SECONDS", "soon"),
        ("ONCUE_NOTARY_POLL_SECONDS", "0"),
        ("ONCUE_NOTARY_POLL_SECONDS", "inf"),
        ("ONCUE_NOTARY_MAX_WAIT", "4x"),
        ("ONCUE_NOTARY_MAX_WAIT", "-1h"),
        ("ONCUE_NOTARY_MAX_WAIT", "infh"),
    ],
)
def test_bad_poll_settings_are_refused(name, value, monkeypatch):
    monkeypatch.setenv("ONCUE_NOTARY_POLL_SECONDS", "300")
    monkeypatch.setenv("ONCUE_NOTARY_MAX_WAIT", "4h")
    monkeypatch.setenv(name, value)
    rec = Poller("In Progress", [])
    with pytest.raises(sa.SigningError, match=name):
        sa.notarize(Path("a.dmg"), "prof", rec, "5m", sleep=rec.sleep)
    assert rec.sleeps == []


def test_timed_out_wait_reports_id_and_does_not_resubmit(monkeypatch):
    monkeypatch.setenv("ONCUE_NOTARY_POLL_SECONDS", "300")
    monkeypatch.setenv("ONCUE_NOTARY_MAX_WAIT", "10m")
    rec = Poller("In Progress", [])
    with pytest.raises(sa.SigningError, match="abc-1.*Check later"):
        sa.notarize(Path("a.dmg"), "prof", rec, "5m", sleep=rec.sleep)
    assert len([c for c in rec.cmds if "notarytool submit" in " ".join(c)]) == 1


def test_pre_rebrand_poll_name_is_still_read_with_a_warning(capsys, monkeypatch):
    monkeypatch.delenv("ONCUE_NOTARY_POLL_SECONDS", raising=False)
    monkeypatch.setenv("SALES_COPILOT_NOTARY_POLL_SECONDS", "7")
    assert sa._env("NOTARY_POLL_SECONDS", "300") == ("SALES_COPILOT_NOTARY_POLL_SECONDS", "7")
    assert "SALES_COPILOT_NOTARY_POLL_SECONDS is deprecated; use ONCUE_NOTARY_POLL_SECONDS" in capsys.readouterr().err


def test_accepted_with_nonzero_exit_fails():
    with pytest.raises(sa.SigningError):
        sa.notarize(Path("a.dmg"), "prof", Recorder(_submit("Accepted", rc=1)), "5m")


@pytest.mark.parametrize("out", ["", "not json", "{}", '{"id": "x"}', "null"])
def test_unparseable_submit_output_fails(out):
    with pytest.raises(sa.SigningError):
        sa.notarize(Path("a.dmg"), "prof", Recorder({"submit": (0, out)}), "5m")


def test_staple_runs_only_after_accepted(tmp_path):
    rec = Recorder(_submit("Invalid"))
    with pytest.raises(sa.SigningError):
        sa.sign_and_notarize_dmg(tmp_path / "a.dmg", "ID", "prof", rec)
    assert not any("staple" in c for c in rec.cmds)
    rec = Recorder(_submit("Accepted"))
    sa.sign_and_notarize_dmg(tmp_path / "a.dmg", "ID", "prof", rec)
    assert rec.cmds[-1][:3] == ["xcrun", "stapler", "staple"]


def test_verify_runs_every_check_and_detaches(tmp_path):
    rec = Recorder()
    sa.verify(tmp_path / "OnCue.app", tmp_path / "a.dmg", rec)
    joined = [" ".join(c) for c in rec.cmds]
    assert "codesign --verify --strict" in joined[0]
    assert "stapler validate" in joined[1]
    assert "--type open --context context:primary-signature -v" in joined[2]
    assert "hdiutil attach" in joined[3]
    assert "--type execute -v" in joined[4] and "OnCue.app" in joined[4]
    assert joined[5].startswith("hdiutil detach")


@pytest.mark.parametrize("failing", ["codesign --verify", "stapler validate", "--type open", "--type execute"])
def test_each_verification_failure_fails(tmp_path, failing):
    rec = Recorder({failing: (3, "bad")})
    with pytest.raises(sa.SigningError):
        sa.verify(tmp_path / "OnCue.app", tmp_path / "a.dmg", rec)
    if failing == "--type execute":
        assert rec.cmds[-1][:2] == ["hdiutil", "detach"]


def test_entitlements_follow_the_macho_file_type_not_the_name(tmp_path):
    fat = tmp_path / "fat"
    fat.write_bytes(
        b"\xca\xfe\xba\xbe"
        + (1).to_bytes(4, "big")
        + b"\0" * 8
        + (28).to_bytes(4, "big")
        + b"\0" * 8
        + macho(MH_EXECUTE)
    )
    assert sa.is_executable(fat)
    for name, kind, want in [("exe", MH_EXECUTE, True), ("lib", MH_DYLIB, False), ("bun", MH_BUNDLE, False)]:
        f = tmp_path / name
        f.write_bytes(macho(kind))
        assert sa.is_executable(f) is want
    short = tmp_path / "short"
    short.write_bytes(b"\xcf\xfa\xed\xfe")
    assert sa.is_executable(short) is False  # truncated header: never entitled


def test_shipped_entitlements_allow_jit_and_reach_the_executable_and_bundle(app):
    """The real entitlements file grants executable memory and is passed to the main executable and the bundle."""
    entitlements = ROOT / "scripts" / "oncue.entitlements"
    rec = Recorder()
    sa.sign_app(app, "ID", entitlements, rec)
    for target in (app / "Contents/MacOS/OnCue", app):
        cmd = next(c for c in rec.cmds if c[-1] == str(target))
        assert "--entitlements" in cmd
        assert cmd[cmd.index("--entitlements") + 1] == str(entitlements)
    with entitlements.open("rb") as fh:
        data = plistlib.load(fh)
    for key in (
        "com.apple.security.device.audio-input",
        "com.apple.security.cs.allow-jit",
        "com.apple.security.cs.allow-unsigned-executable-memory",
    ):
        assert data[key] is True


def test_python_framework_binary_gets_no_entitlements(app, ent):
    rec = Recorder()
    sa.sign_app(app, "ID", ent, rec)
    entitled = {c[-1] for c in rec.cmds if "--entitlements" in c}
    assert not any(p.endswith("Versions/3.12/Python") for p in entitled)


def test_failed_detach_fails_the_verification(tmp_path):
    rec = Recorder({"hdiutil detach": (16, "resource busy")})
    with pytest.raises(sa.SigningError, match="still mounted"):
        sa.verify(tmp_path / "OnCue.app", tmp_path / "a.dmg", rec)


def test_failed_detach_does_not_hide_the_verification_error(tmp_path, capsys):
    rec = Recorder({"--type execute": (3, "rejected"), "hdiutil detach": (16, "resource busy")})
    with pytest.raises(sa.SigningError, match="verification failed"):
        sa.verify(tmp_path / "OnCue.app", tmp_path / "a.dmg", rec)
    err = capsys.readouterr().err
    assert "detach" in err and "resource busy" in err


@pytest.mark.parametrize("failure", [None, "OnCue", "OnCue-runtime", "verify", "entitlements"])
def test_shell_entitlements_and_both_executables_verified(app, failure, capsys, monkeypatch):
    runtime = app / "Contents/MacOS/OnCue-runtime"
    runtime.write_bytes(MACHO)
    for exe in (runtime, runtime.with_name("OnCue")):
        exe.chmod(0o755)
    (app / "Contents/Info.plist").write_bytes(plistlib.dumps({"LSMultipleInstancesProhibited": True}))
    entitlements = ROOT / "scripts/oncue.entitlements"
    if failure in ("OnCue", "OnCue-runtime"):
        runtime.with_name(failure).rename(runtime.with_name("missing"))
    if failure == "entitlements":
        monkeypatch.setattr(sa, "__file__", str(app / "sign_app.py"))
    if failure:
        rec = Recorder({"--verify": (1, "unsigned")}) if failure == "verify" else Recorder()
        with pytest.raises(sa.SigningError):
            sa.sign_app(app, "-", entitlements, rec)
        if failure != "verify":
            assert rec.cmds == []
        return
    monkeypatch.setattr(sa, "run", lambda cmd: pytest.fail(f"ran {cmd}"))
    assert (
        sa.main(["sign_app.py", "app", str(app), "--identity", "-", "--entitlements", str(entitlements), "--dry-run"])
        == 0
    )
    output = capsys.readouterr().out
    assert "OnCue Bar.app" not in output and "--deep" not in output
    assert "nothing signed" in output
    signing = [line for line in output.splitlines() if line.startswith("would run: codesign --force")]
    assert signing[-1].endswith(str(app))
    for name in ("OnCue", "OnCue-runtime"):
        assert any(line.endswith(str(app / "Contents/MacOS" / name)) for line in signing[:-1])
    for name, entitlement in (("OnCue", "oncue-shell.entitlements"), ("OnCue-runtime", "oncue.entitlements")):
        path = app / "Contents/MacOS" / name
        assert any(entitlement in line and line.endswith(str(path)) for line in output.splitlines())
        assert f"codesign --verify --strict {path}" in output
    shell_ent = plistlib.loads((ROOT / "scripts/oncue-shell.entitlements").read_bytes())
    assert shell_ent == {
        "com.apple.security.device.audio-input": True,
        "com.apple.security.personal-information.calendars": True,
    }
    runtime_ent = plistlib.loads(entitlements.read_bytes())
    assert runtime_ent["com.apple.security.cs.allow-jit"]
    assert runtime_ent["com.apple.security.cs.allow-unsigned-executable-memory"]
