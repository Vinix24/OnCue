#!/usr/bin/env python3
"""Assemble ADR-012's Windows payload; run with matching x64 CPython and pip."""

import argparse
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import sysconfig
import tempfile
from importlib.metadata import distributions
from pathlib import Path, PurePosixPath, PureWindowsPath
from urllib.parse import urlparse
from urllib.request import urlopen
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[2]


def require(condition, message):
    if not condition:
        raise ValueError(message)


def matches(pattern, value):
    return isinstance(value, str) and re.fullmatch(pattern, value) is not None


def safe_member(name):
    require(isinstance(name, str) and bool(name), "Empty archive member")
    require(not PureWindowsPath(name).drive and not name.startswith(("/", "\\"))
            and "\\" not in name and ":" not in name and ".." not in PurePosixPath(name).parts,
            f"Unsafe archive member: {name}")
    return name


def load_manifest(path):
    data = json.loads(path.read_text(encoding="utf-8"))
    require(isinstance(data, dict), "Manifest must be an object")
    require(type(data.get("schema_version")) is int and data["schema_version"] == 1, "Unsupported schema_version")
    require(data.get("architecture") == "x64", "Only x64 is supported")
    install = data.get("install")
    require(isinstance(install, list) and len(install) == 2 and install[0] == "oncue[windows]"
            and matches(r"aiosqlite>=\d+\.\d+", install[1]), "Invalid ADR-012 install set")
    hosts = {"python": "www.python.org", "whisper": "github.com", "msvc": "download.visualstudio.microsoft.com",
             "mfc": "download.visualstudio.microsoft.com", "pefile": "files.pythonhosted.org"}
    artifacts = data.get("artifacts")
    require(isinstance(artifacts, dict) and artifacts.keys() == hosts.keys(), "Invalid artifacts")
    for name, artifact in artifacts.items():
        require(isinstance(artifact, dict), f"Invalid artifact: {name}")
        require(matches(r"\d+\.\d+\.\d+", artifact.get("version")), f"Invalid version: {name}")
        require(matches(r"[0-9a-f]{64}", artifact.get("sha256")), f"Invalid SHA-256: {name}")
        url = artifact.get("url")
        require(isinstance(url, str) and url.startswith(f"https://{hosts[name]}/")
                and bool(urlparse(url).path.strip("/")), f"Invalid URL: {name}")
    files = data.get("msvc_files")
    require(isinstance(files, dict) and {"vcruntime140.dll", "vcruntime140_1.dll", "msvcp140.dll"} <= files.keys(),
            "Missing MSVC runtime files")
    for name, entry in files.items():
        require(matches(r"[\w.-]+\.dll", name) and isinstance(entry, dict), "Invalid MSVC entry")
        require(entry.get("artifact") in ("msvc", "mfc"), f"Invalid runtime artifact: {name}")
        member = safe_member(entry.get("member"))
        require(PurePosixPath(member).name == name and matches(r"[0-9a-f]{64}", entry.get("sha256")),
                f"Invalid MSVC member/checksum: {name}")
    system = data.get("system_dlls")
    require(isinstance(system, list) and bool(system)
            and all(matches(r"[a-z0-9_-]+\.(dll|drv)", name) for name in system), "Invalid system DLL list")
    require(not set(files) & set(system), "MSVC must be app-local, not a system prerequisite")
    return data


def verify_sha256(path, expected):
    with path.open("rb") as stream:
        actual = hashlib.file_digest(stream, "sha256").hexdigest()
    require(actual == expected, f"SHA-256 mismatch for {path.name}: {actual}, expected {expected}")


def download(artifact, destination, *, opener=urlopen):
    temporary = destination.with_name(destination.name + ".tmp")
    with opener(artifact["url"], timeout=60) as source, temporary.open("wb") as target:
        shutil.copyfileobj(source, target)
    verify_sha256(temporary, artifact["sha256"])
    os.replace(temporary, destination)
    return destination


def extract_archive(archive, destination):
    with ZipFile(archive) as source:
        for entry in source.infolist():
            member = safe_member(entry.filename)
            require(not stat.S_ISLNK(entry.external_attr >> 16), f"Archive symlink: {member}")
            require((destination / member).resolve().is_relative_to(destination.resolve()),
                    f"Archive destination escapes through symlink: {member}")
        source.extractall(destination)


def configure_pth(destination, version):
    tag = "".join(version.split(".")[:2])
    path = destination / f"python{tag}._pth"
    if not path.is_file() or not (destination / f"python{tag}.zip").is_file():
        raise FileNotFoundError(f"Embedded Python path/stdlib missing: {destination}")
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(f"python{tag}.zip\n.\nsite-packages\nimport site\n", encoding="utf-8")
    os.replace(temporary, path)
    # Embedded Python's site module does not process this custom directory's
    # .pth files automatically. PyWin32 needs them for its native module paths.
    startup = destination / "sitecustomize.py"
    temporary = startup.with_name(startup.name + ".tmp")
    temporary.write_text("import site\nfrom pathlib import Path\n"
                         "site.addsitedir(str(Path(__file__).parent / 'site-packages'))\n", encoding="utf-8")
    os.replace(temporary, startup)


def install_command(manifest, wheel, destination):
    if not wheel.is_file():
        raise FileNotFoundError(wheel)
    project, *dependencies = manifest["install"]
    return [sys.executable, "-m", "pip", "install", "--only-binary=:all:", "--no-compile",
            "--target", str(destination / "site-packages"), "-c", str(ROOT / "constraints.txt"),
            f"{project} @ {wheel.resolve().as_uri()}", *dependencies]


def pe_imports(path):
    # Loaded from the checksum-verified build-tool wheel, never from the payload.
    import pefile

    with pefile.PE(str(path), fast_load=True) as pe:
        header_warnings = list(pe.get_warnings())
        # DLL names suffice; parsing Torch's thousands of symbols exceeds the
        # parser's symbol limit. Delay-load directories are also mandatory.
        pe.parse_data_directories(directories=[1, 13], import_dllnames_only=True)
        imports = []
        for index, attribute in ((1, "DIRECTORY_ENTRY_IMPORT"), (13, "DIRECTORY_ENTRY_DELAY_IMPORT")):
            require(len(pe.OPTIONAL_HEADER.DATA_DIRECTORY) > index, f"Missing PE directory: {path}")
            directory = pe.OPTIONAL_HEADER.DATA_DIRECTORY[index]
            entries = getattr(pe, attribute, [])
            require(not (directory.VirtualAddress or directory.Size) or bool(entries), f"Unreadable imports: {path}")
            imports.extend(entry.dll.decode("ascii") for entry in entries)
        # Forwarder-only python3.dll has no entry point; pefile warns about that
        # valid header. Any additional warning while reading imports is fatal.
        require(pe.get_warnings() == header_warnings, f"Invalid PE imports {path}: {pe.get_warnings()}")
        return imports


def check_dll_resolution(tables, system_dlls):
    require(bool(tables), "Native import table is empty")
    available = {path.name.casefold() for path in tables} | set(system_dlls)
    missing = []
    for path, imports in tables.items():
        require(isinstance(imports, (list, tuple)), f"Invalid import table: {path}")
        for name in imports:
            require(matches(r"[\w.-]+\.(?i:dll|drv|exe|pyd)", name), f"Invalid import name in {path}: {name!r}")
            if name.casefold() not in available:
                missing.append(f"{path}: {name}")
    require(not missing, "Unresolved non-system DLLs:\n" + "\n".join(sorted(missing)))


def inspect_payload(destination, system_dlls, *, reader=pe_imports):
    tables = {path.relative_to(destination): reader(path) for path in destination.rglob("*")
              if path.is_file() and path.suffix.casefold() in {".exe", ".dll", ".pyd"}}
    check_dll_resolution(tables, system_dlls)


def copy_msvc(archive, files, destinations):
    with ZipFile(archive) as source:
        for name, spec in files.items():
            content = source.read(spec["member"])
            require(hashlib.sha256(content).hexdigest() == spec["sha256"], f"SHA-256 mismatch for {name}")
            for destination in destinations:
                target = destination / name
                temporary = target.with_name(name + ".tmp")
                temporary.write_bytes(content)
                os.replace(temporary, target)
                verify_sha256(target, spec["sha256"])


def smoke_payload(destination, *, runner=subprocess.run):
    environment = {key: value for key, value in os.environ.items() if key.upper() not in {"PYTHONPATH", "PYTHONHOME"}}
    runner([str(destination / "python.exe"), "-c", "import oncue, aiosqlite"],
           cwd=destination, env=environment, check=True, timeout=60)


def check_lgpl_license(destination):
    """recurring-ical-events is LGPL-3.0-or-later: its licence text must ship in the payload's dist-info."""
    found = [package for package in distributions(path=[str(destination / "site-packages")])
             if (package.metadata["Name"] or "").replace("_", "-").casefold() == "recurring-ical-events"]
    require(len(found) == 1, "Expected exactly one installed recurring-ical-events distribution")
    texts = [file.read_text() or "" for package in found for file in package.files or []
             if file.name.upper().startswith(("LICENSE", "COPYING")) and file.parent.name != "site-packages"]
    require(any("GNU LESSER GENERAL PUBLIC LICENSE" in text.upper() for text in texts),
            "The LGPL licence text of recurring-ical-events is missing from the payload")


def print_sizes(destination):
    packages = destination / "site-packages"
    require(packages.is_dir(), "Missing site-packages for size report")
    sizes = []
    for package in distributions(path=[str(packages)]):
        files, name = package.files, package.metadata["Name"]
        require(bool(files) and bool(name), "Missing package RECORD/name for size report")
        # Count package files, including wheel .libs directories. pip's RECORD
        # also lists relocated entry-point scripts outside site-packages.
        count = sum(package.locate_file(path).stat().st_size for path in files if ".." not in path.parts)
        sizes.append((count, name))
    require(len(sizes) >= 3, "Expected at least three installed packages")
    total = sum(path.stat().st_size for path in destination.rglob("*") if path.is_file())
    print(f"Payload: {total / 1024**2:.1f} MiB")
    for count, name in sorted(sizes, reverse=True)[:3]:
        print(f"  {name}: {count / 1024**2:.1f} MiB")


def write_package_manifest(destination):
    """Identify the payload using the installed wheel's version, never the build interpreter's."""
    packages = [package for package in distributions(path=[str(destination / "site-packages")])
                if package.metadata["Name"] == "oncue"]
    require(len(packages) == 1, "Expected exactly one installed OnCue distribution")
    version = packages[0].metadata.get("Version")
    require(isinstance(version, str) and bool(version.strip()), "Missing OnCue app version")
    path = destination / "oncue-package.json"
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps({"schema_version": 1, "app_version": version}) + "\n", encoding="utf-8")
    os.replace(temporary, path)


def assemble(manifest, destination):
    version = manifest["artifacts"]["python"]["version"]
    require(sysconfig.get_platform() == "win-amd64" and sys.implementation.name == "cpython"
            and sys.version_info[:2] == tuple(map(int, version.split(".")[:2])),
            f"Run with Windows x64 CPython {version.rsplit('.', 1)[0]} and pip")
    destination.mkdir(parents=True)  # Existing output is refused, including partial builds.
    scratch = Path(tempfile.mkdtemp(prefix="windows-work-", dir=destination.parent))
    print(f"Build inputs retained in {scratch}")
    archives = {name: download(spec, scratch / Path(urlparse(spec["url"]).path).name)
                for name, spec in manifest["artifacts"].items()}
    sys.path.insert(0, str(archives["pefile"]))
    extract_archive(archives["python"], destination)
    configure_pth(destination, version)
    whisper = destination / "whisper"
    extract_archive(archives["whisper"], whisper)
    for executable in ("whisper-cli.exe", "whisper-server.exe"):
        require(len(list(whisper.rglob(executable))) == 1, f"Expected one {executable}")
    for artifact in ("msvc", "mfc"):
        files = {name: spec for name, spec in manifest["msvc_files"].items() if spec["artifact"] == artifact}
        copy_msvc(archives[artifact], files, {destination, *(p.parent for p in whisper.rglob("*.exe"))})
    wheels = scratch / "wheels"
    subprocess.run([sys.executable, "-m", "pip", "wheel", "--no-deps", "--wheel-dir", str(wheels),
                    "-c", str(ROOT / "constraints.txt"), str(ROOT)], check=True)
    built = list(wheels.glob("oncue-*.whl"))
    require(len(built) == 1, "Expected exactly one freshly built OnCue wheel")
    subprocess.run(install_command(manifest, built[0], destination), check=True)
    check_lgpl_license(destination)
    resources = destination / "site-packages/oncue/_resources"
    require(resources.is_dir(), "Installed OnCue resources missing")
    shutil.copyfile(ROOT / ".env.example", resources / ".env.example")
    shutil.copyfile(ROOT / "scripts/windows/oncue_launcher.pyw", destination / "oncue_launcher.pyw")
    inspect_payload(destination, manifest["system_dlls"])
    smoke_payload(destination)
    write_package_manifest(destination)
    print_sizes(destination)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, default=ROOT / "packaging/windows/runtime.json")
    parser.add_argument("--output", type=Path, default=ROOT / "build/windows-payload")
    args = parser.parse_args()
    assemble(load_manifest(args.manifest), args.output.absolute())


if __name__ == "__main__":
    main()
