#!/usr/bin/env python3
"""py2app setup for the native macOS OnCue .app bundle.

Usage (from repo root, with a Python environment that has py2app installed):

    python setup_app.py py2app

This produces ``dist/OnCue.app``. The companion script
``scripts/build_dmg.sh`` wraps this step, codesigning, DMG creation and
notarization hooks.

Design choices:

- py2app is the bundler (mature, macOS-native, Apple-Silicon).
- Whisper/turbo/large-v3 model weights are NOT bundled; the first-run wizard
  downloads the chosen model into ``~/Library/Application Support/OnCue``.
- Default config, sample data, dashboard/presentation assets and the AudioTee
  binary are shipped as read-only bundle resources.
- Writable state (DB, audit ledger, logs, sessions, hub token) resolves at
  runtime to the app-support directory via ``oncue.core.paths``.
"""

from __future__ import annotations

import importlib.util
import os
import re
import shutil
import subprocess
import sys
import sysconfig
import tempfile
from pathlib import Path

from setuptools import setup

REPO_ROOT = Path(__file__).resolve().parent
SRC_ROOT = REPO_ROOT / "src"
APP_NAME = "OnCue"
APP_SCRIPT = REPO_ROOT / "scripts" / "launcher" / "mac_app_main.py"
ICON = REPO_ROOT / "scripts" / "launcher" / "icon" / "sales-copilot.icns"
# The first-start speed check transcribes these fixed clips; without them it fails before
# measuring and never enables the slow-computer routing. They land in the bundle at
# Contents/Resources/scripts/benchmark_assets/, the path resolve_app_resource() gives
# setup_speed.clip_paths() inside the .app. Keep in step with setup_speed.CLIP_NAMES
# (tests/test_packaging.py asserts that). The session eraser also travels from scripts/.
SPEED_CHECK_CLIPS = ("mock_00.wav", "mock_01.wav", "mock_02.wav", "mock_03.wav")
SPEED_CHECK_CLIPS_DIR = REPO_ROOT / "scripts" / "benchmark_assets"
# py2app copies parts of the build machine's Homebrew Python into the app without their license
# texts. The names here become directories under Contents/Resources/licenses/.
RUNTIME_LICENSES = {
    "python": Path(sysconfig.get_path("stdlib")) / "LICENSE.txt",
    "openssl": Path("/opt/homebrew/opt/openssl@3/LICENSE.txt"),
    "mpdecimal": Path("/opt/homebrew/opt/mpdecimal/COPYRIGHT.txt"),
    "xz": Path("/opt/homebrew/opt/xz/COPYING.0BSD"),
}
# Every program and library in the app, and where its texts are: a directory from RUNTIME_LICENSES or a
# heading in THIRD_PARTY_LICENSES.md ("#### name" is a Python package). A program with another library
# built into it has more than one. SQLite is public domain and has none.
PROGRAM_LICENSES = {
    "Python": ("python",),
    "libcrypto": ("openssl",),
    "libssl": ("openssl",),
    "libmpdec": ("mpdecimal",),
    "liblzma": ("xz",),
    "libsqlite3": ("public domain",),
    "whisper-cli": ("### whisper.cpp",),
    "whisper-server": ("### whisper.cpp", "### JSON for Modern C++"),
    "audiotee": ("### AudioTee",),
    "libportaudio": ("### PortAudio",),
    "libmlx": ("#### mlx", "### JSON for Modern C++", "### gguflib"),
    "libjaccl": ("#### mlx",),
    "libllvmlite": ("#### llvmlite",),
    **dict.fromkeys(("libgcc_s", "libgfortran", "libquadmath"), ("#### scipy",)),
    **dict.fromkeys(("libc10", "libomp", "libshm", "libtorch", "libtorch_cpu"), ("#### torch",)),
    **dict.fromkeys(("libtorch_global_deps", "libtorch_python"), ("#### torch",)),
    **dict.fromkeys(("protoc", "protoc-3", "torch_shm_manager"), ("#### torch",)),
}
MACHO_MAGIC = (b"\xcf\xfa\xed\xfe", b"\xca\xfe\xba\xbe")


def _read_version() -> str:
    """Read the project version from ``pyproject.toml``."""
    import tomllib

    pyproject = REPO_ROOT / "pyproject.toml"
    with pyproject.open("rb") as f:
        data = tomllib.load(f)
    return str(data["project"]["version"])


def _collect_resources() -> list[str | tuple[str, list[str]]]:
    """Return the list of resources to embed in the .app bundle.

    Only small, read-only assets are bundled. Large model weights under
    ``vendor/whisper.cpp/models/`` are deliberately omitted.
    """
    resources: list[str | tuple[str, list[str]]] = []

    def _add_dir(name: str) -> None:
        src = REPO_ROOT / name
        if src.is_dir():
            resources.append(str(src))

    # Configuration shipped as defaults; ``seed_app_support_defaults()`` copies
    # these into the writable app-support tree on first launch.
    _add_dir("config")

    # Tiny bundled sample for the "Toon me wat het doet" first-screen button.
    _add_dir("data/samples")

    # Dashboard and presentation static assets served by the embedded hub.
    _add_dir("dashboard")
    _add_dir("presentation")

    # The What's new tab reads CHANGELOG.md next to the dashboard (Contents/Resources/).
    resources.append(("", [str(REPO_ROOT / "CHANGELOG.md")]))
    resources.append(("scripts", [str(REPO_ROOT / "scripts/purge_session.py")]))

    # The fixed clips the first-start speed check measures (setup_speed.clip_paths()). The
    # target path is what resolve_app_resource("scripts/benchmark_assets") returns in the
    # .app. A build with a clip missing would ship an app whose check cannot run, so fail
    # the build instead of producing that bundle.
    clips = [SPEED_CHECK_CLIPS_DIR / name for name in SPEED_CHECK_CLIPS]
    missing = [str(path) for path in clips if not path.is_file()]
    if missing:
        raise RuntimeError(f"speed-check clips missing: {', '.join(missing)}")
    resources.append(("scripts/benchmark_assets", [str(path) for path in clips]))

    # Prebuilt whisper.cpp and AudioTee, the programs release-macos-binaries.yml packs
    # into oncue-macos-arm64.tar.gz. The directory comes from ONCUE_BINARIES_DIR
    # (scripts/build_dmg.sh sets it). The target paths are the ones the code resolves
    # through resolve_app_resource(): bin/audiotee and vendor/whisper.cpp/build/bin/.
    binaries = os.environ.get("ONCUE_BINARIES_DIR", "")
    if binaries:
        bin_dir = Path(binaries)
        wanted = {
            "whisper-cli": "vendor/whisper.cpp/build/bin",
            "whisper-server": "vendor/whisper.cpp/build/bin",
            "audiotee": "bin",
        }
        for name, target in wanted.items():
            if not (bin_dir / name).is_file():
                raise RuntimeError(f"ONCUE_BINARIES_DIR={binaries} has no {name}")
            resources.append((target, [str(bin_dir / name)]))

    return resources


def _license_resources(listing: Path) -> list[tuple[str, list[str]]]:
    """The license texts in the app: OnCue's own, ``listing`` (every package) and the runtime's."""
    own = [REPO_ROOT / "LICENSE", REPO_ROOT / "LICENSE-COMMERCIAL.md", listing]
    missing = [str(path) for path in [*own, *RUNTIME_LICENSES.values()] if not path.is_file()]
    if missing:
        raise RuntimeError(f"license texts missing: {', '.join(missing)}")
    runtime = [(f"licenses/{name}", [str(path)]) for name, path in RUNTIME_LICENSES.items()]
    return [("", [str(path) for path in own]), *runtime]


def _is_program(path: Path) -> bool:
    """A program or library inside a Python package. The .so files are the package's own code."""
    if path.suffix == ".so" or path.is_symlink() or not path.is_file():
        return False
    with path.open("rb") as fh:
        return fh.read(4) in MACHO_MAGIC


def _check_program_licenses(app: Path) -> None:
    """Stop the build when a program or library in the finished app has no license text."""
    resources = app / "Contents" / "Resources"
    listing = (resources / "THIRD_PARTY_LICENSES.md").read_text(encoding="utf-8")
    programs = [
        *(app / "Contents" / "Frameworks").iterdir(),
        *(resources / "bin").glob("*"),
        *(resources / "vendor/whisper.cpp/build/bin").glob("*"),
        *filter(_is_program, (resources / "lib").rglob("*")),
    ]

    def has_text(where: str) -> bool:
        if where.startswith("#"):
            heading = re.search(rf"^{re.escape(where)}( .*)?$", listing, re.MULTILINE)
            return heading is not None and "```text" in re.split(r"\n#{3,4} ", listing[heading.end() :])[0]
        in_directory = where in RUNTIME_LICENSES and any((resources / "licenses" / where).glob("*"))
        return in_directory or where == "public domain"

    without = []
    for path in programs:
        texts = PROGRAM_LICENSES.get(path.name.split(".")[0], ())
        if not texts or not all(map(has_text, texts)):
            without.append(path.name)
    if without:
        raise RuntimeError(f"no license text in the app for: {', '.join(sorted(without))}")


def _clean_build_artifacts() -> None:
    """Remove previous py2app build directories to avoid stale bundles."""
    for name in ("build", "dist"):
        path = REPO_ROOT / name
        if path.exists():
            shutil.rmtree(path)


# Packages that carry Mach-O files (dylibs, .so). codesign cannot reach a file inside python312.zip,
# so they ship as real directories under Contents/Resources/lib/python3.12/:
#   _sounddevice_data (libportaudio), llvmlite (libllvmlite): regular packages, the py2app
#     "packages" option copies them as they are.
#   mlx (libmlx, libjaccl) and google (google-genai, google-auth): namespace packages (no
#     __init__.py). py2app's own lookup fails on them ("No module named 'mlx'"), so _Py2appUnzipped
#     resolves them through importlib, and drops their modules and synthetic __init__ from the zip
#     (a regular package in the zip would hide the namespace directory on disk).
UNZIPPED_BINARY_PACKAGES = ["mlx", "google", "_sounddevice_data", "llvmlite"]


def _package_dir(name: str) -> str:
    """The one directory of an importable (namespace) package, without importing it."""
    spec = importlib.util.find_spec(name)
    locations = list(spec.submodule_search_locations or ()) if spec is not None else []
    if len(locations) != 1:
        raise RuntimeError(f"cannot unzip {name}: expected one package directory, found {locations}")
    return os.path.realpath(locations[0])


def info_plist(version: str) -> dict[str, object]:
    """The Info.plist entries of the app bundle.

    ``NSAudioCaptureUsageDescription`` is what macOS shows before the system-audio
    tap (the other side of the call) may record. There is no camera use anywhere in
    the app, so no camera usage description is shipped.
    """
    return {
        "CFBundleName": APP_NAME,
        "CFBundleShortVersionString": version,
        "CFBundleIdentifier": "nl.vincentvandeth.oncue",
        "LSMinimumSystemVersion": "14.2",
        # Finder starts the app without a UTF-8 locale; Python would then decode child output as ASCII.
        "LSEnvironment": {"PYTHONUTF8": "1"},
        "NSMicrophoneUsageDescription": (
            "OnCue needs microphone access to analyse your side of the sales conversation."
        ),
        "NSCalendarsFullAccessUsageDescription": (
            "OnCue reads calendar items only to name a call recording; notes stay on this Mac."
        ),
        "NSAudioCaptureUsageDescription": (
            "OnCue records your Mac's audio output, which is the other side of your call, "
            "so it can transcribe what your prospect or the other participants say."
        ),
    }


def main() -> None:
    # Fail fast if py2app is not installed in the build environment.
    try:
        import py2app  # noqa: F401
    except ImportError as exc:  # pragma: no cover - build-time guard
        raise RuntimeError("py2app is required to build the .app bundle. Install it with: pip install py2app") from exc

    # When invoked as ``python setup_app.py py2app``, py2app is the only
    # setuptools command we care about.
    if len(sys.argv) < 2 or sys.argv[1] != "py2app":
        sys.argv.insert(1, "py2app")

    # Optional: start from a clean slate so the manifest tests never see stale
    # files. Comment this out if you want incremental builds during development.
    _clean_build_artifacts()

    from py2app.build_app import py2app as py2app_command

    class _Py2appUnzipped(py2app_command):
        """py2app that also unzips namespace packages (see UNZIPPED_* above)."""

        def get_bootstrap(self, bootstrap):
            if isinstance(bootstrap, str) and bootstrap in UNZIPPED_BINARY_PACKAGES:
                return _package_dir(bootstrap)
            return super().get_bootstrap(bootstrap)

        def create_binaries(self, py_files, pkgdirs, extensions, loader_files):
            # py2app writes a namespace package into the zip as a synthetic empty __init__ plus its
            # modules; the pkgdirs filter does not catch these. Keep them out of the zip by name.
            def zipped(mod):
                ident = getattr(mod, "identifier", "")
                return not any(ident == n or ident.startswith(f"{n}.") for n in UNZIPPED_BINARY_PACKAGES)

            return super().create_binaries([m for m in py_files if zipped(m)], pkgdirs, extensions, loader_files)

    # Make sure the package is importable during build analysis.
    if str(SRC_ROOT) not in sys.path:
        sys.path.insert(0, str(SRC_ROOT))

    # modulegraph walks the AST of the large ML packages recursively and overflows
    # the default limit of 1000.
    sys.setrecursionlimit(20000)

    # py2app refuses ``install_requires``, which setuptools derives from the
    # dependencies in pyproject.toml. setuptools only reads pyproject.toml from the
    # working directory, so run setup() from an empty one and point py2app's output
    # at the repo explicitly. Every path below is absolute.
    sys.argv += ["--dist-dir", str(REPO_ROOT / "dist"), "--bdist-base", str(REPO_ROOT / "build")]
    app_script, resources, version = str(APP_SCRIPT), _collect_resources(), _read_version()
    work_dir = Path(tempfile.mkdtemp(prefix="oncue-py2app-"))
    # Made here, from the environment the app is built from, so the list always matches the app.
    listing = work_dir / "THIRD_PARTY_LICENSES.md"
    generator = REPO_ROOT / "scripts" / "generate_third_party_licenses.py"
    subprocess.run([sys.executable, str(generator), "--require-texts", "--output", str(listing)], check=True)
    resources += _license_resources(listing)
    os.chdir(work_dir)

    setup(
        name=APP_NAME,
        version=version,
        app=[app_script],
        cmdclass={"py2app": _Py2appUnzipped},
        options={
            "py2app": {
                # Packages in "packages" are copied as real directories, not into python312.zip:
                # codesign cannot reach a Mach-O inside a zip and notarization rejects it
                # (scripts/check_zip_macho.py fails the build when one is left in the zip).
                "packages": [
                    "oncue",
                    "starlette",
                    "fastapi",
                    "uvicorn",
                    "anyio",
                    "h11",
                    "websockets",
                    # silero_vad reads its model from package data, so it needs a real directory.
                    "silero_vad",
                    *UNZIPPED_BINARY_PACKAGES,
                ],
                "includes": [
                    "aiohttp",
                    "litellm",
                    "dotenv",
                    "yaml",
                    "pydantic",
                    "rich",
                    "numpy",
                    "sounddevice",
                    "mlx_whisper",
                    "semantic_router",
                    "sentence_transformers",
                    "instructor",
                    "aiosqlite",
                    "google.genai",
                    "groq",
                    "openai",
                    "ollama",
                ],
                "excludes": [
                    "tests",
                    "test",
                    "pytest",
                    "pip",
                    "setuptools",
                    "wheel",
                    "py2app",
                    "ruff",
                    "mypy",
                    "pip_audit",
                    "IPython",
                    "jupyter",
                    "matplotlib",
                    "tkinter",
                ],
                "resources": resources,
                "plist": info_plist(version),
                # The entry point (scripts/launcher/mac_app_main.py) reads no argv.
                "argv_emulation": False,
                "iconfile": str(ICON) if ICON.is_file() else "",
            }
        },
        setup_requires=["py2app"],
    )
    _check_program_licenses(REPO_ROOT / "dist" / f"{APP_NAME}.app")


if __name__ == "__main__":
    main()
