#!/usr/bin/env python3
"""Assemble the freshly built shell and py2app runtime (app-schil 2.8)."""

import argparse
import os
import plistlib
import shutil
import sys
import tomllib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from sign_app import is_executable  # noqa: E402


def assemble(app: Path, shell: Path) -> None:
    main = app / "Contents/MacOS/OnCue"
    runtime = main.with_name("OnCue-runtime")
    if runtime.exists() or runtime.is_symlink():
        raise ValueError("bundle already has OnCue-runtime; rebuild before assembling")
    for executable in (main, shell):
        if not executable.is_file() or not os.access(executable, os.X_OK) or not is_executable(executable):
            raise ValueError(f"not an executable Mach-O: {executable}")
    plist = app / "Contents/Info.plist"
    info = plistlib.loads(plist.read_bytes())
    version = tomllib.loads((Path(__file__).resolve().parents[1] / "pyproject.toml").read_text())["project"]["version"]
    info.update(
        CFBundleExecutable="OnCue",
        CFBundleVersion=version,
        CFBundleShortVersionString=version,
        LSMultipleInstancesProhibited=True,
        LSMinimumSystemVersion="14.2",
        NSPrincipalClass="NSApplication",
        LSApplicationCategoryType="public.app-category.business",
    )
    info["LSEnvironment"] = {**info.get("LSEnvironment", {}), "PYTHONUTF8": "1"}
    nested = app / "Contents/Helpers/OnCue Bar.app"
    if nested.is_symlink():
        raise ValueError(f"refusing nested bar symlink: {nested}")
    temporary = plist.with_suffix(".plist.tmp")
    temporary.write_bytes(plistlib.dumps(info))
    shutil.copy2(shell, main.with_name("OnCue.tmp"))
    main.rename(runtime)
    os.replace(main.with_name("OnCue.tmp"), main)
    if nested.exists():
        shutil.rmtree(nested)
    os.replace(temporary, plist)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("app", type=Path)
    parser.add_argument("shell", type=Path)
    args = parser.parse_args()
    assemble(args.app, args.shell)
