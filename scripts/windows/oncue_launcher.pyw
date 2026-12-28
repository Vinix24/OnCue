"""Console-free Windows entry point for the packaged one-server app (ADR-012)."""

import ctypes
import io
import json
import logging
import os
import socket
import subprocess
import sys
import webbrowser
from collections.abc import Callable
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from dotenv import dotenv_values

from oncue.core import env_writer
from oncue.core.app_speed_check import start_after_download
from oncue.core.config import WebSocketConfig, load_env
from oncue.core.file_lock import LockHeldError, try_lock_exclusive
from oncue.core.model_download import ModelDownloader, model_spec
from oncue.core.paths import (
    ensure_app_support_tree,
    resolve_app_path,
    resolve_app_resource,
    seed_app_support_defaults,
)

logger = logging.getLogger(__name__)

_LAZY = ("serve", "open_front_door", "StartRefusedError")


def _load_server() -> None:
    """Import the server only after the user-data tree and defaults exist.

    ``oncue.__main__`` builds the hub at import, and that reads the catalogues from user data.
    Names already present in the module (a test double) are kept.
    """
    ensure_app_support_tree()
    seed_app_support_defaults()
    from oncue.__main__ import open_front_door
    from oncue.server.main import StartRefusedError, serve

    for name, value in (("serve", serve), ("open_front_door", open_front_door),
                        ("StartRefusedError", StartRefusedError)):
        globals().setdefault(name, value)


def _refused_error() -> type[Exception]:
    """The refusal type; importing ``oncue.server.main`` does not build the hub."""
    from oncue.server.main import StartRefusedError

    return StartRefusedError


def __getattr__(name: str):
    if name not in _LAZY:
        raise AttributeError(name)
    _load_server()
    return globals()[name]


def cpu_threads() -> int:
    """Match install.ps1: physical cores minus one, bounded to 2–8 threads."""
    try:
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
             "(Get-CimInstance Win32_Processor -ErrorAction Stop | Measure-Object NumberOfCores -Sum).Sum"],
            capture_output=True, text=True, check=True, timeout=10,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        physical = int(result.stdout.strip())
        if physical < 1:
            raise ValueError("No physical cores reported")
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        logger.warning("CPU query failed; using half the logical cores: %s", exc)
        physical = max(1, (os.cpu_count() or 1) // 2)
    return max(2, min(8, physical - 1))


def prepare_env() -> None:
    """Seed once, or repair only binaries proven to be starter-managed."""
    root = Path(sys.executable).resolve().parent
    target, metadata = resolve_app_path(".env"), resolve_app_path("windows-launcher.json")
    with env_writer._WRITE_LOCK:
        binaries = {}
        for key, name in (("WHISPER_CPP_BINARY", "whisper-cli.exe"),
                          ("WHISPER_CPP_SERVER_BINARY", "whisper-server.exe")):
            matches = list((root / "whisper").rglob(name))
            if len(matches) != 1 or not matches[0].is_file():
                raise ValueError(f"Expected exactly one {name} under {root / 'whisper'}")
            binaries[key] = str(matches[0])
        if not target.exists():
            example = resolve_app_resource(".env.example")
            example.read_text(encoding="utf-8")  # A broken payload must not silently seed an empty template.
            env_writer.set_env_vars({
                **binaries, "WHISPER_BACKEND": "whisper.cpp", "WHISPER_MODEL": model_spec().identifier,
                "WHISPER_CPP_MODEL_PATH": str(resolve_app_path("models") / model_spec().filename),
                "WHISPER_MODEL_SOURCE": "installer", "LLM_PROVIDER": "none", "AUDIO_CAPTURE_METHOD": "",
                "WHISPER_CPP_THREADS": str(cpu_threads()),
            }, env_path=target, example_path=example)
        else:
            current = dotenv_values(stream=io.StringIO(target.read_text(encoding="utf-8")), interpolate=False)
            try:
                previous = json.loads(metadata.read_text(encoding="utf-8"))
                if (not isinstance(previous, dict) or type(previous.get("schema_version")) is not int
                        or previous["schema_version"] != 1
                        or not isinstance(previous.get("install_root"), str)
                        or not Path(previous["install_root"]).is_absolute()
                        or not isinstance(previous.get("binaries"), dict)
                        or previous["binaries"].keys() != binaries.keys()
                        or any(not isinstance(v, str) or not Path(v).is_absolute()
                               for v in previous["binaries"].values())):
                    raise ValueError("Invalid starter metadata")
            except (OSError, ValueError) as exc:
                logger.warning("Cannot establish managed paths (%s); leaving possibly stale binaries: %s",
                               exc, {key: current.get(key) for key in binaries})
                return
            if previous["install_root"] == str(root):
                return
            updates = {key: value for key, value in binaries.items() if current.get(key) == previous["binaries"][key]}
            if updates:
                env_writer.set_env_vars(updates, env_path=target)
            binaries = {**previous["binaries"], **updates}
        env_writer._replace_atomically(metadata, json.dumps({
            "schema_version": 1, "install_root": str(root), "binaries": binaries,
        }, indent=2) + "\n")


_EDGE_APP_PATH = r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\msedge.exe"


def _read_app_path_registry(hive: str, subkey: str) -> str | None:
    """Default value of an ``App Paths`` key, or ``None`` when the key is absent (Windows only)."""
    import winreg  # Only exists on Windows; imported here so the module still imports elsewhere.

    try:
        with winreg.OpenKey(getattr(winreg, hive), subkey) as key:
            value, _ = winreg.QueryValueEx(key, "")
    except OSError:
        return None
    return value if isinstance(value, str) and value else None


def find_edge(
    *,
    read_registry: Callable[[str, str], str | None] = _read_app_path_registry,
    exists: Callable[[str], bool] = os.path.isfile,
    environ: "os._Environ[str] | dict[str, str]" = os.environ,
) -> str | None:
    """Path of ``msedge.exe``: App Paths registry first, then the standard install folders."""
    candidates: list[str] = []
    for hive in ("HKEY_LOCAL_MACHINE", "HKEY_CURRENT_USER"):
        try:
            registered = read_registry(hive, _EDGE_APP_PATH)
        except OSError:  # An unreadable hive is the same as an absent key: try the next source.
            registered = None
        if registered:
            candidates.append(registered.strip('"'))
    for variable in ("ProgramFiles(x86)", "ProgramFiles"):
        base = environ.get(variable)
        if base:
            candidates.append(os.path.join(base, "Microsoft", "Edge", "Application", "msedge.exe"))
    return next((path for path in candidates if exists(path)), None)


def _start_detached(argv: list[str]) -> None:
    flags = sum(getattr(subprocess, name, 0)
                for name in ("DETACHED_PROCESS", "CREATE_NO_WINDOW", "CREATE_NEW_PROCESS_GROUP"))
    subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     close_fds=True, creationflags=flags)


def open_app_window(
    url: str,
    *,
    find: Callable[[], str | None] = find_edge,
    start: Callable[[list[str]], object] = _start_detached,
    fallback: Callable[[str], object] = webbrowser.open,
) -> None:
    """Open ``url`` as an Edge app window (no tabs, no address bar); use the default browser without Edge."""
    edge = find()
    if edge:
        try:
            start([edge, f"--app={url}"])
        except OSError as exc:
            logger.warning("Edge app window failed (%s); using the default browser.", exc)
        else:
            logger.info("Opened OnCue in an Edge app window.")
            return
    else:
        logger.info("Edge not found; using the default browser.")
    fallback(url)


def open_app_front_door(port: int) -> str | None:
    """The front door for the packaged starter: same readiness wait and guard, Edge app window as opener."""
    return open_front_door(port, opener=open_app_window)


def run() -> int:
    """Hold a starter lock through initialization and serving, including model startup."""
    with resolve_app_path("data/windows-launcher.lock").open("a+b") as lock:
        try:
            try_lock_exclusive(lock)
        except LockHeldError as exc:
            raise _refused_error()("OnCue is already running on this computer.") from exc
        seed_app_support_defaults()
        _load_server()
        prepare_env()
        load_env()
        port = WebSocketConfig.from_env().port
        try:
            with socket.socket() as probe:
                probe.bind(("127.0.0.1", port))
        except OSError as exc:
            raise _refused_error()(f"OnCue cannot use port {port}: {exc}") from exc
        downloader = ModelDownloader()
        logger.info("Speech model: %s", model_spec())
        downloader.ensure()
        start_after_download(downloader)
        return serve(["--port", str(port)], model_downloader=downloader, open_browser=open_app_front_door)


def main() -> int:
    ensure_app_support_tree()
    with resolve_app_path("data/logs/windows-launcher.log").open("a", encoding="utf-8", buffering=1) as log:
        with redirect_stdout(log), redirect_stderr(log):
            handler = logging.StreamHandler(log)
            root = logging.getLogger()
            level = root.level
            root.addHandler(handler)
            root.setLevel(logging.INFO)
            try:
                return run()
            except _refused_error() as exc:
                logger.error("Start refused: %s", exc)
                ctypes.windll.user32.MessageBoxW(None, str(exc), "OnCue", 0x10)
                return 1
            except Exception:
                logger.exception("OnCue could not start")
                return 1
            finally:
                root.removeHandler(handler)
                handler.close()
                root.setLevel(level)


if __name__ == "__main__":
    raise SystemExit(main())
