"""Offline installer contracts; no Windows runtime or compiler required."""

import configparser
import importlib.util
import json
import os
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/windows/build_installer.py"
VERSION = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]


def test_inno_per_user_upgrade_shortcuts_and_uninstall_contract():
    text = (ROOT / "packaging/windows/oncue.iss").read_text()
    sections = configparser.ConfigParser(interpolation=None, strict=False, delimiters=("=",))
    sections.read_string("[Setup]\n" + text.split("[Setup]", 1)[1].split("\n[", 1)[0])
    setup = sections["Setup"]
    expected = {
        "AppId": "{{F51CE63E-9381-4ED8-82A1-45C29C8DB279}", "AppName": "OnCue",
        "PrivilegesRequired": "lowest", "DefaultDirName": r"{localappdata}\Programs\OnCue",
        "AppVersion": "{#AppVersion}", "OutputBaseFilename": "OnCue-{#AppVersion}-x64",
        "UsePreviousAppDir": "yes", "CloseApplications": "yes", "CloseApplicationsFilter": "*.exe,*.dll,*.pyd",
        "RestartApplications": "no", "Uninstallable": "yes", "CreateUninstallRegKey": "yes",
        "ArchitecturesAllowed": "x64compatible", "ArchitecturesInstallIn64BitMode": "x64compatible",
    }
    assert all(setup[key] == value for key, value in expected.items())
    assert 'Source: "{#PayloadDir}\\*"; DestDir: "{app}"' in text
    assert "recursesubdirs createallsubdirs" in text
    icons = text.split("[Icons]", 1)[1].split("\n[", 1)[0].strip().splitlines()
    assert len(icons) == 2
    for entry in icons:
        assert 'Filename: "{app}\\pythonw.exe"' in entry
        assert 'Parameters: "-B ""{app}\\oncue_launcher.pyw"""' in entry
        assert 'WorkingDir: "{app}"' in entry
    assert 'Name: "{userprograms}\\OnCue"' in icons[0]
    assert 'Name: "{userdesktop}\\OnCue"' in icons[1] and "Tasks: desktopicon" in icons[1]
    assert 'Name: "desktopicon";' in text and "Flags: unchecked" in text
    assert not any(word in text.lower() for word in
                   ("bypass", "powershell", "{sys}", "{commonpf}", "vc_redist", "runas", "[code]"))


def test_uninstall_never_recursively_deletes_user_files():
    text = (ROOT / "packaging/windows/oncue.iss").read_text()
    if "[UninstallDelete]" in text:
        for entry in text.split("[UninstallDelete]", 1)[1].split("\n[", 1)[0].strip().splitlines():
            if entry.startswith(";"):
                continue
            name = entry.split('Name: "', 1)[1].split('"', 1)[0]
            assert name.startswith("{app}\\") and ".." not in name
            assert not any(character in name for character in "*?")
            assert "Type: files;" in entry


@pytest.mark.parametrize("section,index", [("Icons", 0), ("Icons", 1), ("Run", 0)])
def test_installed_launches_disable_bytecode_from_startup(tmp_path, section, index):
    text = (ROOT / "packaging/windows/oncue.iss").read_text()
    entry = text.split(f"[{section}]", 1)[1].split("\n[", 1)[0].strip().splitlines()[index]
    parameters = entry.split('Parameters: "', 1)[1].split(";", 1)[0]
    assert parameters == '-B ""{app}\\oncue_launcher.pyw"""'
    flag = parameters.split()[0]
    # Import real source in a fresh process, including the startup hook, with no cached files.
    (tmp_path / "build_installer.py").write_bytes(SCRIPT.read_bytes())
    (tmp_path / "sitecustomize.py").write_bytes(SCRIPT.read_bytes())
    result = subprocess.run(
        [sys.executable, flag, "-c", "import sys, build_installer; assert sys.dont_write_bytecode; "
         "assert 'sitecustomize' in sys.modules"],
        cwd=tmp_path, env={**os.environ, "PYTHONPATH": str(tmp_path), "PYTHONDONTWRITEBYTECODE": ""},
        capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert not list(tmp_path.rglob("__pycache__"))
    assert not list(tmp_path.rglob("*.pyc"))


@pytest.fixture
def builder():
    spec = importlib.util.spec_from_file_location("windows_installer", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def payload(tmp_path):
    directory = tmp_path / "payload with spaces"
    directory.mkdir()
    for name in ("python.exe", "pythonw.exe", "oncue_launcher.pyw"):
        (directory / name).touch()
    (directory / "oncue-package.json").write_text(json.dumps({"schema_version": 1, "app_version": VERSION}))
    return directory


def test_build_command_uses_checkout_version_and_absolute_paths(builder, payload, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    command, artifact = builder.build_command(Path(payload.name), Path("installer output"), compiler="C:/Inno/ISCC.exe")
    assert command == ["C:/Inno/ISCC.exe", f"/DAppVersion={VERSION}", f"/DPayloadDir={payload}",
                       f"/O{tmp_path / 'installer output'}", str(ROOT / "packaging/windows/oncue.iss")]
    assert artifact == tmp_path / f"installer output/OnCue-{VERSION}-x64.exe"


@pytest.mark.parametrize("content", [None, "{", "null", "[]", "{}", "\udcff"])
def test_missing_unreadable_or_malformed_manifest_fails(builder, payload, tmp_path, content):
    manifest = payload / "oncue-package.json"
    manifest.rename(payload / "saved.json")
    if content is not None:
        manifest.write_bytes(content.encode("utf-8", errors="surrogateescape"))
    with pytest.raises((OSError, ValueError)):
        builder.build_command(payload, tmp_path / "out")
    if content is None:
        manifest.mkdir()
        with pytest.raises(OSError):
            builder.build_command(payload, tmp_path / "out")


@pytest.mark.parametrize("field", ["schema_version", "app_version"])
@pytest.mark.parametrize("bad", [None, True, 2, "", "unknown", [], {}])
def test_invalid_manifest_evidence_fails(builder, payload, tmp_path, field, bad):
    manifest = {"schema_version": 1, "app_version": VERSION}
    manifest[field] = bad
    (payload / "oncue-package.json").write_text(json.dumps(manifest))
    with pytest.raises(ValueError):
        builder.build_command(payload, tmp_path / "out")
    del manifest[field]
    (payload / "oncue-package.json").write_text(json.dumps(manifest))
    with pytest.raises(ValueError):
        builder.build_command(payload, tmp_path / "out")


@pytest.mark.parametrize("name", ["python.exe", "pythonw.exe", "oncue_launcher.pyw"])
def test_incomplete_payload_fails(builder, payload, tmp_path, name):
    (payload / name).rename(payload / (name + ".saved"))
    with pytest.raises(FileNotFoundError, match=name):
        builder.build_command(payload, tmp_path / "out")


@pytest.mark.parametrize("content", ["[", "[project]", '[project]\nversion=3',
                                      'project="invalid"', '[project]\nversion="../escape"'])
def test_invalid_project_version_fails(builder, payload, tmp_path, content):
    project = tmp_path / "pyproject.toml"
    project.write_text(content)
    with pytest.raises(ValueError):
        builder.build_command(payload, tmp_path / "out", project=project)


def test_output_inside_payload_is_refused(builder, payload):
    with pytest.raises(ValueError, match="outside"):
        builder.build_command(payload, payload / "output")


def test_checksum_matches_bytes_and_replaces_atomically(builder, tmp_path):
    artifact = tmp_path / "OnCue-1.0.0-x64.exe"
    artifact.write_bytes(b"abc")
    sidecar = artifact.with_suffix(".exe.sha256")
    sidecar.write_text("previous checksum")
    assert builder.write_sha256(artifact) == sidecar
    assert sidecar.read_text() == ("ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
                                   "  OnCue-1.0.0-x64.exe\n")
    assert not sidecar.with_suffix(".sha256.tmp").exists()


@pytest.mark.parametrize("failure", ["missing", "empty", "directory", "replace"])
def test_checksum_io_failures_stay_visible(builder, tmp_path, failure):
    artifact = tmp_path / "installer.exe"
    sidecar = artifact.with_suffix(".exe.sha256")
    if failure == "directory":
        artifact.mkdir()
    elif failure in ("empty", "replace"):
        artifact.write_bytes(b"abc" if failure == "replace" else b"")
    if failure == "replace":
        sidecar.mkdir()
    with pytest.raises((OSError, ValueError)):
        builder.write_sha256(artifact)
    assert not sidecar.is_file()


@pytest.mark.parametrize("check", [True, False])
def test_cli_without_iscc_validates_and_reports_command(builder, payload, tmp_path, check):
    output = tmp_path / "out"
    command, _ = builder.build_command(payload, output, compiler="missing-iscc")
    result = subprocess.run([sys.executable, str(SCRIPT), "--payload", str(payload), "--output", str(output),
                             "--iscc", "missing-iscc", *(["--check"] if check else [])],
                            capture_output=True, text=True, env={**os.environ, "PATH": ""}, timeout=30)
    assert result.returncode == (0 if check else 1)
    assert subprocess.list2cmdline(command) in result.stdout
    if not check:
        assert "Inno Setup" in result.stderr and "--check" in result.stderr
    assert not output.exists()


@pytest.mark.parametrize("content", [None, "{", "{}"])
def test_cli_invalid_manifest_fails_even_in_check_mode(tmp_path, content):
    if content is not None:
        (tmp_path / "oncue-package.json").write_text(content)
    result = subprocess.run([sys.executable, str(SCRIPT), "--payload", str(tmp_path), "--check"],
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 1 and "Installer build failed" in result.stderr
    if content is None:
        assert "oncue-package.json" in result.stderr


def test_compiler_failure_is_not_success(builder, payload, tmp_path):
    # A real executable rejecting ISCC arguments exercises subprocess error handling.
    result = subprocess.run([sys.executable, str(SCRIPT), "--payload", str(payload),
                             "--output", str(tmp_path / "out"), "--iscc", sys.executable],
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 1 and "failed" in result.stderr
    assert not list((tmp_path / "out").glob("*.sha256"))


def test_existing_artifact_is_not_reused(builder, payload, tmp_path):
    output = tmp_path / "out"
    output.mkdir()
    _, artifact = builder.build_command(payload, output)
    artifact.write_bytes(b"previous build")
    assert builder.main(["--payload", str(payload), "--output", str(output), "--iscc", sys.executable]) == 1
    assert artifact.read_bytes() == b"previous build"
    assert not artifact.with_suffix(".exe.sha256").exists()
