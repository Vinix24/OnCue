#!/usr/bin/env python3
"""Compile a per-user Windows installer from an assembled ADR-012 payload."""

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def build_command(payload, output, *, compiler="iscc", project=ROOT / "pyproject.toml"):
    """Validate inputs, returning the ISCC argument list and expected artifact path."""
    metadata = tomllib.loads(project.read_text(encoding="utf-8"))
    project_metadata = metadata.get("project")
    version = project_metadata.get("version") if isinstance(project_metadata, dict) else None
    if not isinstance(version, str) or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+[A-Za-z0-9.+-]*", version):
        raise ValueError("Invalid or missing project version in pyproject.toml")
    payload, output = payload.resolve(), output.resolve()
    manifest = json.loads((payload / "oncue-package.json").read_text(encoding="utf-8"))
    if (not isinstance(manifest, dict) or type(manifest.get("schema_version")) is not int
            or manifest["schema_version"] != 1):
        raise ValueError("Unsupported packaging manifest schema_version; expected 1")
    if manifest.get("app_version") != version:
        raise ValueError("Packaging manifest app_version must match pyproject.toml; rebuild the payload")
    for name in ("python.exe", "pythonw.exe", "oncue_launcher.pyw"):
        if not (payload / name).is_file():
            raise FileNotFoundError(f"Required payload file missing: {payload / name}")
    if output.is_relative_to(payload):
        raise ValueError("Installer output must be outside the payload directory")
    script = ROOT / "packaging/windows/oncue.iss"
    if not script.is_file():
        raise FileNotFoundError(script)
    return ([compiler, f"/DAppVersion={version}", f"/DPayloadDir={payload}", f"/O{output}", str(script)],
            output / f"OnCue-{version}-x64.exe")


def write_sha256(artifact):
    """Hash the completed installer and atomically publish its checksum sidecar."""
    with artifact.open("rb") as stream:
        if os.fstat(stream.fileno()).st_size == 0:
            raise ValueError(f"Installer is empty: {artifact}")
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    sidecar = artifact.with_suffix(artifact.suffix + ".sha256")
    temporary = sidecar.with_name(sidecar.name + ".tmp")
    temporary.write_text(f"{digest}  {artifact.name}\n", encoding="utf-8")
    os.replace(temporary, sidecar)
    return sidecar


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--payload", type=Path, default=ROOT / "build/windows-payload")
    parser.add_argument("--output", type=Path, default=ROOT / "build/windows-installer")
    parser.add_argument("--iscc", default="iscc", help="Inno Setup compiler name or full path")
    parser.add_argument("--check", action="store_true", help="Validate and print the Windows command without compiling")
    args = parser.parse_args(argv)
    try:
        compiler = shutil.which(args.iscc)
        command, artifact = build_command(args.payload, args.output, compiler=compiler or args.iscc)
        print(subprocess.list2cmdline(command), flush=True)
        if args.check:
            return 0
        if compiler is None:
            raise FileNotFoundError("Inno Setup compiler not found; install Inno Setup 6.3+ and add iscc to PATH "
                                    "or use --iscc. Use --check for validation without compiling.")
        if artifact.exists():
            raise FileExistsError(f"Installer already exists: {artifact}; choose a new --output directory")
        artifact.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(command, check=True)
        checksum = write_sha256(artifact)
        print(f"Built {artifact}\nChecksum: {checksum}")
        return 0
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        print(f"Installer build failed: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
