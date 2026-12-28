"""Offline contract tests for the Windows runtime assembler."""

import hashlib
import importlib.util
import io
import json
import os
import stat
import subprocess
import sys
from pathlib import Path
from zipfile import ZipFile, ZipInfo

import pytest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("windows_payload", ROOT / "scripts/windows/build_payload.py")
payload = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(payload)
MANIFEST = ROOT / "packaging/windows/runtime.json"


@pytest.mark.parametrize("version", ["2.3.4", None, ""])
def test_packaging_manifest_uses_installed_wheel_version(tmp_path, monkeypatch, version):
    from oncue.core import paths

    metadata = tmp_path / "site-packages/oncue-2.3.4.dist-info"
    metadata.mkdir(parents=True)
    (metadata / "METADATA").write_text("Name: oncue\n" + (f"Version: {version}\n" if version is not None else ""))
    monkeypatch.delattr(sys, "frozen", raising=False)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "python.exe"))
    manifest = tmp_path / "oncue-package.json"
    if not version:
        with pytest.raises(ValueError, match="version"):
            payload.write_package_manifest(tmp_path)
        assert not manifest.exists()
        return
    payload.write_package_manifest(tmp_path)
    assert json.loads(manifest.read_text()) == {"schema_version": 1, "app_version": version}
    assert not manifest.with_suffix(".json.tmp").exists()
    assert paths.is_packaged_app() is True


def test_packaging_manifest_refuses_missing_package(tmp_path):
    with pytest.raises(ValueError, match="OnCue"):
        payload.write_package_manifest(tmp_path)
    assert not (tmp_path / "oncue-package.json").exists()


def test_packaging_manifest_write_failure_preserves_previous_manifest(tmp_path, monkeypatch):
    metadata = tmp_path / "site-packages/oncue-2.3.4.dist-info"
    metadata.mkdir(parents=True)
    (metadata / "METADATA").write_text("Name: oncue\nVersion: 2.3.4\n")
    manifest = tmp_path / "oncue-package.json"
    original = '{"schema_version":1,"app_version":"1.0.0"}'
    manifest.write_text(original)

    def denied(source, target):
        assert source == manifest.with_suffix(".json.tmp") and target == manifest
        raise PermissionError("manifest replacement denied")

    monkeypatch.setattr(payload.os, "replace", denied)
    with pytest.raises(PermissionError, match="replacement denied"):
        payload.write_package_manifest(tmp_path)
    assert manifest.read_text() == original


def test_manifest_matches_adr_and_installer():
    manifest = payload.load_manifest(MANIFEST)
    adr = (ROOT / "docs/decisions/ADR-012-windows-packaging.md").read_text()
    assert manifest["install"] == ["oncue[windows]", "aiosqlite>=0.20"]
    assert all(f"`{requirement}`" in adr for requirement in manifest["install"])
    assert manifest["artifacts"]["python"]["version"].startswith("3.12.")
    whisper = manifest["artifacts"]["whisper"]
    installer = (ROOT / "scripts/install.ps1").read_text()
    assert f"$WhisperCppVersion = 'v{whisper['version']}'" in installer
    assert f"$WhisperCppSha256 = '{whisper['sha256']}'" in installer
    assert set(manifest["msvc_files"]) >= {
        "vcruntime140.dll", "vcruntime140_1.dll", "msvcp140.dll", "vcomp140.dll",
        "vcruntime140_threads.dll", "msvcp140_atomic_wait.dll", "mfc140u.dll",
    }
    assert not set(manifest["msvc_files"]) & set(manifest["system_dlls"])


@pytest.mark.parametrize("field", [
    "schema_version", "architecture", "install", "artifacts", "msvc_files", "system_dlls",
])
@pytest.mark.parametrize("bad", [None, "unknown", [], {}])
def test_manifest_rejects_invalid_fields(tmp_path, field, bad):
    manifest = json.loads(MANIFEST.read_text())
    manifest[field] = bad
    path = tmp_path / "runtime.json"
    path.write_text(json.dumps(manifest))
    with pytest.raises(ValueError):
        payload.load_manifest(path)


@pytest.mark.parametrize("field", ["version", "url", "sha256"])
@pytest.mark.parametrize("bad", [None, "", "unknown", 7])
def test_manifest_rejects_invalid_artifact(tmp_path, field, bad):
    manifest = json.loads(MANIFEST.read_text())
    manifest["artifacts"]["python"][field] = bad
    path = tmp_path / "runtime.json"
    path.write_text(json.dumps(manifest))
    with pytest.raises(ValueError):
        payload.load_manifest(path)


def test_manifest_missing_unreadable_or_malformed(tmp_path):
    with pytest.raises(OSError):
        payload.load_manifest(tmp_path / "missing.json")
    with pytest.raises(OSError):
        payload.load_manifest(tmp_path)
    path = tmp_path / "runtime.json"
    path.write_text("{")
    with pytest.raises(ValueError):
        payload.load_manifest(path)
    for key in json.loads(MANIFEST.read_text()):
        manifest = json.loads(MANIFEST.read_text())
        del manifest[key]
        path.write_text(json.dumps(manifest))
        with pytest.raises(ValueError):
            payload.load_manifest(path)


@pytest.mark.parametrize("bad", ["http://example.test/a.zip", "https://example.test/a.zip"])
def test_manifest_rejects_untrusted_downloads(tmp_path, bad):
    manifest = json.loads(MANIFEST.read_text())
    manifest["artifacts"]["python"]["url"] = bad
    path = tmp_path / "runtime.json"
    path.write_text(json.dumps(manifest))
    with pytest.raises(ValueError):
        payload.load_manifest(path)


def test_download_checks_bytes_before_publishing(tmp_path):
    data = b"verified archive bytes"
    artifact = {"url": "https://example.test/archive", "sha256": hashlib.sha256(data).hexdigest()}
    calls = []

    def opener(url, *, timeout):
        calls.append((url, timeout))
        return io.BytesIO(data)

    target = tmp_path / "download.zip"
    assert payload.download(artifact, target, opener=opener) == target
    assert target.read_bytes() == data
    assert calls == [(artifact["url"], 60)]
    artifact["sha256"] = "0" * 64
    with pytest.raises(ValueError, match="SHA-256"):
        payload.download(artifact, tmp_path / "bad.zip", opener=opener)
    assert not (tmp_path / "bad.zip").exists()
    with pytest.raises(OSError):
        payload.verify_sha256(tmp_path / "missing", artifact["sha256"])


def test_download_propagates_read_failure(tmp_path):
    def unavailable(*args, **kwargs):
        raise OSError("network unavailable")

    with pytest.raises(OSError, match="network unavailable"):
        payload.download({"url": "https://example.test/a"}, tmp_path / "a", opener=unavailable)


@pytest.mark.parametrize("imports", [["COMPANION.DLL"], ["kernel32.dll"], ["api-ms-win-crt-runtime-l1-1-0.dll"]])
def test_dll_resolution_accepts_payload_and_explicit_system_imports(imports):
    manifest = payload.load_manifest(MANIFEST)
    tables = {Path("python.exe"): imports, Path("lib/companion.dll"): []}
    payload.check_dll_resolution(tables, manifest["system_dlls"])


def test_native_extension_can_import_another_pyd():
    payload.check_dll_resolution({Path("dde.pyd"): ["win32ui.pyd"], Path("win32ui.pyd"): []}, [])


@pytest.mark.parametrize("imports", [None, "kernel32.dll", [None], [""], ["../kernel32.dll"],
                                     ["missing.dll"], ["api-ms-win-invented-l1-1-0.dll"], ["vcruntime140.dll"]])
def test_dll_resolution_fails_closed(imports):
    manifest = payload.load_manifest(MANIFEST)
    with pytest.raises(ValueError):
        payload.check_dll_resolution({Path("python.exe"): imports}, manifest["system_dlls"])


def test_native_scan_checks_every_file_and_propagates_reader_errors(tmp_path):
    for name in ("app.EXE", "lib.dll", "module.pyd", "readme.txt"):
        (tmp_path / name).touch()
    seen = []

    def reader(path):
        seen.append(path.name)
        return ["kernel32.dll"]

    payload.inspect_payload(tmp_path, ["kernel32.dll"], reader=reader)
    assert sorted(seen) == ["app.EXE", "lib.dll", "module.pyd"]

    def broken(path):
        raise ValueError("corrupt PE")

    with pytest.raises(ValueError, match="corrupt PE"):
        payload.inspect_payload(tmp_path, [], reader=broken)
    with pytest.raises(ValueError, match="empty"):
        payload.check_dll_resolution({}, [])


def test_pth_is_relative_and_contains_payload_packages(tmp_path):
    manifest = payload.load_manifest(MANIFEST)
    tag = "".join(manifest["artifacts"]["python"]["version"].split(".")[:2])
    path = tmp_path / f"python{tag}._pth"
    path.write_text("old path")
    (tmp_path / f"python{tag}.zip").touch()
    payload.configure_pth(tmp_path, manifest["artifacts"]["python"]["version"])
    assert path.read_text().splitlines() == [f"python{tag}.zip", ".", "site-packages", "import site"]
    with pytest.raises(FileNotFoundError):
        payload.configure_pth(tmp_path / "absent", manifest["artifacts"]["python"]["version"])


def test_embedded_site_processes_dependency_pth_files(tmp_path):
    version = payload.load_manifest(MANIFEST)["artifacts"]["python"]["version"]
    tag = "".join(version.split(".")[:2])
    (tmp_path / f"python{tag}._pth").touch()
    (tmp_path / f"python{tag}.zip").touch()
    packages = tmp_path / "site-packages"
    (packages / "extension-path").mkdir(parents=True)
    (packages / "dependency.pth").write_text("extension-path\n")
    payload.configure_pth(tmp_path, version)
    code = ("import runpy, sys; runpy.run_path(sys.argv[1]); "
            "assert sys.argv[2] in sys.path")
    subprocess.run([payload.sys.executable, "-S", "-c", code, str(tmp_path / "sitecustomize.py"),
                    str(packages / "extension-path")], check=True)


def test_install_command_uses_new_wheel_and_constraints(tmp_path):
    manifest = payload.load_manifest(MANIFEST)
    wheel = tmp_path / "oncue-1.0.0-py3-none-any.whl"
    wheel.touch()
    command = payload.install_command(manifest, wheel, tmp_path / "payload")
    assert command[:4] == [payload.sys.executable, "-m", "pip", "install"]
    assert command[command.index("--target") + 1] == str(tmp_path / "payload/site-packages")
    assert command[command.index("-c") + 1] == str(ROOT / "constraints.txt")
    assert command[-2:] == [f"oncue[windows] @ {wheel.as_uri()}", "aiosqlite>=0.20"]
    assert "--only-binary=:all:" in command
    with pytest.raises(FileNotFoundError):
        payload.install_command(manifest, tmp_path / "absent.whl", tmp_path)


@pytest.mark.parametrize("member", ["../escape.dll", "/escape.dll", "C:/escape.dll", "folder/../../escape.dll"])
def test_archive_rejects_escaping_paths(tmp_path, member):
    archive = tmp_path / "archive.zip"
    with ZipFile(archive, "w") as zf:
        zf.writestr(member, b"invalid")
    with pytest.raises(ValueError):
        payload.extract_archive(archive, tmp_path / "out")


def test_archive_extracts_real_zip(tmp_path):
    archive = tmp_path / "archive.zip"
    with ZipFile(archive, "w") as zf:
        zf.writestr("nested/runtime.dll", b"verified")
    payload.extract_archive(archive, tmp_path / "out")
    assert (tmp_path / "out/nested/runtime.dll").read_bytes() == b"verified"


def test_archive_rejects_symlink_entries_and_destinations(tmp_path):
    archive = tmp_path / "archive.zip"
    entry = ZipInfo("link.dll")
    entry.external_attr = (stat.S_IFLNK | 0o777) << 16
    with ZipFile(archive, "w") as zf:
        zf.writestr(entry, "elsewhere")
    with pytest.raises(ValueError, match="symlink"):
        payload.extract_archive(archive, tmp_path / "out")
    (tmp_path / "out").mkdir()
    (tmp_path / "out/link.dll").symlink_to(tmp_path / "outside.dll")
    with ZipFile(archive, "w") as zf:
        zf.writestr("link.dll", b"invalid")
    with pytest.raises(ValueError, match="symlink"):
        payload.extract_archive(archive, tmp_path / "out")


@pytest.mark.parametrize("member", ["../runtime.dll", "/runtime.dll", "C:/runtime.dll", None])
def test_manifest_rejects_unsafe_msvc_member(tmp_path, member):
    manifest = json.loads(MANIFEST.read_text())
    manifest["msvc_files"]["msvcp140.dll"]["member"] = member
    path = tmp_path / "runtime.json"
    path.write_text(json.dumps(manifest))
    with pytest.raises(ValueError):
        payload.load_manifest(path)


@pytest.mark.parametrize("bad", [None, [], "unknown", "missing"])
def test_manifest_rejects_invalid_runtime_artifact(tmp_path, bad):
    manifest = json.loads(MANIFEST.read_text())
    entry = manifest["msvc_files"]["msvcp140.dll"]
    entry["artifact"] = bad
    if bad == "missing":
        del entry["artifact"]
    path = tmp_path / "runtime.json"
    path.write_text(json.dumps(manifest))
    with pytest.raises(ValueError):
        payload.load_manifest(path)


def test_msvc_members_are_verified_at_each_destination(tmp_path):
    content = b"synthetic DLL content"
    archive = tmp_path / "runtime.zip"
    with ZipFile(archive, "w") as zf:
        zf.writestr("crt/runtime.dll", content)
    spec = {"runtime.dll": {"member": "crt/runtime.dll", "sha256": hashlib.sha256(content).hexdigest()}}
    destinations = [tmp_path / name for name in ("python", "whisper")]
    for path in destinations:
        path.mkdir()
        (path / "runtime.dll").write_bytes(b"old runtime")
    payload.copy_msvc(archive, spec, destinations)
    assert all((path / "runtime.dll").read_bytes() == content for path in destinations)
    spec["runtime.dll"]["sha256"] = "0" * 64
    with pytest.raises(ValueError, match="SHA-256"):
        payload.copy_msvc(archive, spec, destinations)
    spec["runtime.dll"]["member"] = "absent.dll"
    with pytest.raises(KeyError):
        payload.copy_msvc(archive, spec, destinations)


def test_smoke_unsets_python_environment_and_propagates_exit_failure(tmp_path, monkeypatch):
    monkeypatch.setenv("PYTHONPATH", "unrelated-checkout")
    monkeypatch.setenv("PYTHONHOME", "unrelated-python")

    def run(command, **kwargs):
        assert command == [str(tmp_path / "python.exe"), "-c", "import oncue, aiosqlite"]
        assert kwargs["cwd"] == tmp_path
        assert kwargs["check"] is True
        assert kwargs["timeout"] == 60
        assert not {"PYTHONPATH", "PYTHONHOME"} & {key.upper() for key in kwargs["env"]}
        return subprocess.run([payload.sys.executable, "-c", "raise SystemExit(7)"], **kwargs)

    with pytest.raises(subprocess.CalledProcessError) as error:
        payload.smoke_payload(tmp_path, runner=run)
    assert error.value.returncode == 7
    assert os.environ["PYTHONPATH"] == "unrelated-checkout"


def test_size_report_has_total_and_three_largest_packages(tmp_path, capsys):
    for name, count in (("tiny", 1), ("small", 20), ("medium", 30), ("large", 40)):
        directory = tmp_path / "site-packages" / name
        directory.mkdir(parents=True)
        (directory / "data").write_bytes(b"x" * count)
        metadata = directory.with_name(f"{name}-1.dist-info")
        metadata.mkdir()
        (metadata / "METADATA").write_text(f"Name: {name}\nVersion: 1\n")
        (metadata / "RECORD").write_text(f"{name}/data,,{count}\n../../bin/entrypoint,,1\n")
    payload.print_sizes(tmp_path)
    lines = capsys.readouterr().out.splitlines()
    assert lines[0].startswith("Payload:")
    assert [line.split(":")[0].strip() for line in lines[1:]] == ["large", "medium", "small"]
    with pytest.raises(ValueError, match="Missing site-packages"):
        payload.print_sizes(tmp_path / "missing")


def test_size_report_rejects_missing_record(tmp_path):
    metadata = tmp_path / "site-packages/broken-1.dist-info"
    metadata.mkdir(parents=True)
    (metadata / "METADATA").write_text("Name: broken\nVersion: 1\n")
    with pytest.raises(ValueError, match="Missing package RECORD/name"):
        payload.print_sizes(tmp_path)


def test_wrong_build_python_is_rejected_before_output_created(tmp_path, monkeypatch):
    manifest = payload.load_manifest(MANIFEST)
    version = manifest["artifacts"]["python"]["version"]
    major, minor = map(int, version.split(".")[:2])
    monkeypatch.setattr(payload.sys, "version_info", (major, minor + 1, 0))
    with pytest.raises(ValueError, match="Windows x64 CPython"):
        payload.assemble(manifest, tmp_path / "payload")
    assert not (tmp_path / "payload").exists()


def _fake_dist(root, name, files):
    info = root / "site-packages" / f"{name.replace('-', '_')}-1.0.dist-info"
    info.mkdir(parents=True)
    (info / "METADATA").write_text(f"Name: {name}\nVersion: 1.0\n")
    record = [f"{info.name}/METADATA,,"]
    for relative, text in files.items():
        (info / relative).parent.mkdir(parents=True, exist_ok=True)
        (info / relative).write_text(text)
        record.append(f"{info.name}/{relative},,")
    (info / "RECORD").write_text("\n".join(record) + "\n")


def test_lgpl_text_present_in_payload_passes(tmp_path):
    _fake_dist(tmp_path, "recurring-ical-events", {"licenses/LICENSE": "GNU LESSER GENERAL PUBLIC LICENSE\nVersion 3"})
    payload.check_lgpl_license(tmp_path)


@pytest.mark.parametrize("files", [{}, {"licenses/LICENSE": "MIT"}, {"METADATA2": "GNU LESSER GENERAL PUBLIC LICENSE"}])
def test_lgpl_text_missing_or_wrong_fails_closed(tmp_path, files):
    _fake_dist(tmp_path, "recurring-ical-events", files)
    with pytest.raises(ValueError, match="LGPL"):
        payload.check_lgpl_license(tmp_path)


def test_lgpl_check_refuses_missing_distribution(tmp_path):
    _fake_dist(tmp_path, "other-package", {"licenses/LICENSE": "GNU LESSER GENERAL PUBLIC LICENSE"})
    with pytest.raises(ValueError, match="recurring-ical-events"):
        payload.check_lgpl_license(tmp_path)
