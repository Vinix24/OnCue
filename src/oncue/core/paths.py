"""Application path resolution helpers for dev, installed, and frozen macOS .app builds.

Three modes, distinguished at runtime:

- **Dev/editable checkout**: a ``pyproject.toml`` is found by walking up from
  this source file (true for a repo clone and for ``pip install -e .``, since
  the editable install still points back at the real repo tree). The project
  root is used as the base, preserving the existing cwd-relative layout.
- **Installed (non-editable) package**: a plain ``pip install .`` — no
  ``pyproject.toml`` reachable from this file, because only the
  ``oncue`` package itself was copied into ``site-packages``. Writable
  data goes to a per-OS user data directory (never ``site-packages`` itself —
  that directory is not guaranteed writable and gets wiped on upgrade/reinstall);
  read-only resources (dashboard, presentation, config defaults) are resolved
  against a ``_resources`` directory shipped inside the installed package via
  ``[tool.hatch.build.targets.wheel.force-include]`` in ``pyproject.toml``.
- **Frozen py2app ``.app`` bundle**: ``sys.frozen`` is set. Writable data goes
  to ``~/Library/Application Support/OnCue``; read-only resources
  resolve against the bundle's ``Contents/Resources`` directory.

The user data folder was called ``SalesCopilot`` before the rebrand; the first use moves it
to ``OnCue`` (see ``_choose_data_dir()``). Nothing is ever deleted or merged; an empty ``OnCue``
next to a ``SalesCopilot`` with recordings is set aside as ``OnCue.unused-<UTC time>``.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import secrets
import sys
import threading
import time
from pathlib import Path

try:
    import fcntl
except ImportError:  # no flock (Windows): cannot prove the old folder is free, so it never moves
    fcntl = None  # type: ignore[assignment]

logger = logging.getLogger(__name__)

_APP_SUPPORT_DIR_NAME = "OnCue"
_OLD_APP_SUPPORT_DIR_NAME = "SalesCopilot"
# The shell's and the server's single-instance locks, and the pin of a process that uses the old folder.
_IN_USE_LOCK = "run/in-use.lock"
_OLD_LOCKS = ("run/shell.lock", "data/run/one-server.lock", _IN_USE_LOCK)
_OLD_RUN_FILES = ("data/run/copilot.json", "data/run/notetaker.json")  # 1.0.0 holds no lock
_MOVE_LOCK = ".oncue-move.lock"  # shared with the shell, in the parent of both folders
_OLD_ENV_KEY = re.compile(r"^(\s*(?:export\s+)?)SALES_COPILOT_(\w+)(?=\s*=)", re.MULTILINE)
_chosen: dict[Path, Path] = {}
_chosen_lock = threading.Lock()
_pins: list[int] = []  # shared locks on <old>/run/in-use.lock, held for the process lifetime


def is_frozen_app() -> bool:
    """Return ``True`` when running inside a py2app/frozen ``.app`` bundle.

    py2app sets ``sys.frozen`` to the string ``"macosx_app"``, other freezers to ``True``;
    any value but ``False``/``None``/empty means frozen.
    """
    return bool(getattr(sys, "frozen", False))


def is_packaged_app() -> bool:
    """Recognize a frozen macOS app or a validated manifest beside the interpreter.

    Windows payloads use ``oncue-package.json`` with integer ``schema_version`` 1
    and a nonempty string ``app_version``. This does not change resource resolution.
    Missing, unreadable or invalid manifests never establish packaged status.
    """
    if is_frozen_app():
        return True
    manifest = Path(sys.executable).resolve().parent / "oncue-package.json"
    try:
        data = json.loads(manifest.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return False
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        logger.warning("Cannot read packaging manifest %s: %s", manifest, exc)
        return False
    return (
        isinstance(data, dict)
        and type(data.get("schema_version")) is int
        and data["schema_version"] == 1
        and isinstance(data.get("app_version"), str)
        and bool(data["app_version"].strip())
    )


def _bundle_resources_dir() -> Path:
    """Return the frozen ``.app`` ``Contents/Resources`` directory.

    In a py2app bundle ``sys.executable`` points to the executable inside
    ``Contents/MacOS``, so two parents up is ``Contents/Resources``.
    """
    return Path(sys.executable).resolve().parent.parent / "Resources"


def _find_repo_root() -> Path | None:
    """Locate the repository root by walking up from this source file.

    Returns ``None`` when no ``pyproject.toml`` is found -- the case for a
    normal (non-editable) ``pip install``, where only the ``oncue``
    package is present on disk, with no attached repo checkout.
    """
    here = Path(__file__).resolve()
    for parent in here.parents:
        if (parent / "pyproject.toml").exists():
            return parent
    return None


def _installed_package_root() -> Path:
    """Return the installed ``oncue`` package directory.

    ``paths.py`` lives at ``oncue/core/paths.py``, so two parents up is
    the package root -- ``.../site-packages/oncue`` for a normal
    install. Bundled read-only resources ship inside it at ``_resources/``
    (see ``[tool.hatch.build.targets.wheel.force-include]``).
    """
    return Path(__file__).resolve().parent.parent


def _installed_package_resources_dir() -> Path:
    """Read-only resources bundled inside an installed (non-editable) package."""
    return _installed_package_root() / "_resources"


def _installed_package_data_dir() -> Path:
    """Per-OS user data directory for a normal (non-editable, non-frozen) install.

    Never ``site-packages`` itself: that directory is not guaranteed writable
    (system Python, read-only volumes) and its contents are not preserved
    across an upgrade or reinstall.
    """
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return _data_dir_in(Path(base))
    if sys.platform == "darwin":
        return _data_dir_in(Path.home() / "Library" / "Application Support")
    # Linux / other POSIX: XDG Base Directory spec.
    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return _data_dir_in(Path(base))


def _data_dir_in(parent: Path) -> Path:
    """The data folder under ``parent``, decided once per process (see ``_choose_data_dir()``)."""
    new = parent / _APP_SUPPORT_DIR_NAME
    with _chosen_lock:
        if new not in _chosen:
            _chosen[new] = _choose_data_dir(parent / _OLD_APP_SUPPORT_DIR_NAME, new)
        return _chosen[new]


def _old_in_use(old: Path) -> bool:
    """True when another process holds a lock in ``old`` or a run file there is not proof of no process."""
    for rel in _OLD_LOCKS:
        try:
            fd = os.open(old / rel, os.O_RDONLY)
        except FileNotFoundError:
            continue
        except OSError:
            return True
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return True
        finally:
            os.close(fd)
    for rel in _OLD_RUN_FILES:
        try:
            pid = json.loads((old / rel).read_text())["pid"]
            if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
                return True  # unreadable: cannot prove it is dead
            os.kill(pid, 0)
        except (FileNotFoundError, ProcessLookupError):
            continue
        except (OSError, OverflowError, ValueError, KeyError, TypeError):
            return True  # PermissionError means alive; anything unreadable is not proof of dead
        return True
    return False


def _choose_data_dir(old: Path, new: Path) -> Path:
    """Under the shared move lock, decide on a fresh look at both folders (see ``_decide()``)."""
    if fcntl is None:
        return _decide(old, new, may_move=False)
    try:
        fd = os.open(old.parent / _MOVE_LOCK, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    except OSError as exc:
        logger.warning("cannot open %s (%s); not moving %s this run", old.parent / _MOVE_LOCK, exc, old)
        return _decide(old, new, may_move=False)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
        except OSError as exc:  # e.g. ENOTSUP on a network home
            logger.warning("cannot lock %s (%s); not moving %s this run", old.parent / _MOVE_LOCK, exc, old)
            return _decide(old, new, may_move=False)
        return _decide(old, new, may_move=True)
    finally:
        os.close(fd)


def _has_session(folder: Path) -> bool | None:
    """Whether ``folder/data/sessions`` has an entry not starting with ``.``; ``None`` when that cannot be read."""
    try:
        with os.scandir(folder / "data" / "sessions") as entries:
            return any(not e.name.startswith(".") for e in entries)  # a Finder .DS_Store is no recording
    except FileNotFoundError:
        return False
    except OSError:
        return None


def _pick(old: Path, new: Path, may_move: bool) -> tuple[Path, str | None]:
    """The folder to use when both exist, and why; ``(new, None)`` when ``new`` is unused, empty: set it aside."""
    if not may_move:
        return new, "the move lock is not held"
    if _old_in_use(new):
        return new, f"{new} is in use"
    if _has_session(new) is not False:
        return new, f"{new} holds recordings"
    if _old_in_use(old):
        return old, f"{old} is in use and {new} is empty"
    if _has_session(old) is not True:
        return new, f"{old} holds no recordings"
    return new, None


def _decide(old: Path, new: Path, *, may_move: bool) -> Path:
    """Move ``old`` to ``new`` when only ``old`` exists, or when ``new`` is an unused empty folder; pin the result."""
    if os.path.lexists(new):
        use, reason = _pick(old, new, may_move) if os.path.lexists(old) else (new, "")
        if reason is None:
            aside = new.with_name(f"{new.name}.unused-{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}")
            try:
                if os.path.lexists(aside):
                    raise FileExistsError(str(aside))
                os.rename(new, aside)
            except OSError as exc:
                reason = f"could not set {new} aside ({exc})"
            else:
                logger.warning("set the empty %s aside as %s; moving %s there", new, aside, old)
                return _move(old, new)
        if reason:
            logger.warning("both %s and %s exist; using %s and moving nothing: %s", old, new, use, reason)
        if use == new:
            _rename_old_env_keys(new / ".env")  # the only-OnCue retry after a move that stopped half-way
        return _pin(use)
    if not os.path.lexists(old):
        return new  # neither exists: nothing to pin, nothing a launch could move
    if not may_move or _old_in_use(old):
        logger.warning("%s is in use by another OnCue; not moving it to %s this run", old, new)
        return _pin(old)
    return _move(old, new)


def _pin(old: Path) -> Path:
    """Hold a shared lock on ``old/run/in-use.lock`` for the process lifetime, so no launch moves ``old``."""
    if fcntl is None:
        return old
    fd = -1
    try:
        (old / "run").mkdir(mode=0o700, exist_ok=True)
        fd = os.open(old / _IN_USE_LOCK, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except OSError as exc:
        if fd >= 0:
            os.close(fd)
        logger.warning("cannot pin %s (%s); another launch may move it", old, exc)
        return old
    _pins.append(fd)
    return old


def _move(old: Path, new: Path) -> Path:
    """Rename ``old`` to ``new`` and return the folder to use; ``old`` when it is still there."""
    try:
        os.rename(old, new)
    except OSError as exc:
        if os.path.lexists(old) or not os.path.lexists(new):
            logger.warning("could not move %s to %s (%s); using %s this run", old, new, exc, old)
            return _pin(old)
        logger.info("%s was moved to %s by another process", old, new)
    else:
        logger.info("moved %s to %s", old, new)
    _rename_old_env_keys(new / ".env")
    return _pin(new)


def _rename_old_env_keys(env: Path) -> None:
    """Rename ``SALES_COPILOT_<X>=`` keys to ``ONCUE_<X>=``; values, order and comments stay.

    A key whose ``ONCUE_<X>`` is already in the file keeps its old name. The file is written
    to a 0600 temporary file and renamed over the original; on any error it stays as it was.
    """
    try:
        text = env.read_bytes().decode("utf-8")
    except FileNotFoundError:
        return
    except (OSError, UnicodeDecodeError) as exc:
        logger.warning("could not read %s to rename its settings (%s); old names stay in use", env, exc)
        return
    present = set(re.findall(r"^\s*(?:export\s+)?ONCUE_(\w+)\s*=", text, re.MULTILINE))
    renamed = _OLD_ENV_KEY.sub(lambda m: m[0] if m[2] in present else f"{m[1]}ONCUE_{m[2]}", text)
    if renamed == text:
        return
    tmp = env.with_name(f".env.{os.getpid()}.{secrets.token_hex(4)}.tmp")  # one per writer
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(renamed.encode("utf-8"))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, env)
    except OSError as exc:
        with contextlib.suppress(OSError):
            os.unlink(tmp)  # leave no copy of the secrets behind
        logger.warning("could not rename the settings in %s (%s); old names stay in use", env, exc)


def resolve_app_support() -> Path:
    """Return the base directory for writable application data.

    - Frozen ``.app``: ``~/Library/Application Support/OnCue``.
    - Dev/editable checkout: the repository root.
    - Installed (non-editable) package: a per-OS user data directory --
      never ``site-packages`` (see ``_installed_package_data_dir()``).

    The returned path is *not* created automatically; callers that need the
    directory should call ``ensure_app_support_tree()`` or create it themselves.
    """
    if is_frozen_app():
        return _data_dir_in(Path.home() / "Library" / "Application Support")
    repo_root = _find_repo_root()
    if repo_root is not None:
        return repo_root
    return _installed_package_data_dir()


def resolve_app_path(relative: str | Path) -> Path:
    """Resolve ``relative`` against the writable app-support base.

    In dev this preserves the existing cwd-relative layout (e.g.
    ``config/pain_points.yaml`` resolves to ``<repo>/config/pain_points.yaml``);
    in a frozen app, or a normal installed package, it resolves under the
    per-mode app-support base (see ``resolve_app_support()``).
    """
    rel = Path(relative)
    if rel.anchor:  # also a Windows rooted path without a drive (\x)
        raise ValueError(f"relative path required, got {relative!r}")
    return resolve_app_support() / rel


def resolve_app_resource(relative: str | Path) -> Path:
    """Resolve a bundled read-only resource path.

    - Frozen ``.app``: ``Contents/Resources/<relative>``.
    - Dev/editable checkout: the repository root.
    - Installed (non-editable) package: the ``_resources/<relative>`` directory
      shipped inside the installed package (see
      ``_installed_package_resources_dir()``).
    """
    rel = Path(relative)
    if rel.anchor:  # also a Windows rooted path without a drive (\x)
        raise ValueError(f"relative path required, got {relative!r}")
    if is_frozen_app():
        return _bundle_resources_dir() / rel
    repo_root = _find_repo_root()
    if repo_root is not None:
        return repo_root / rel
    return _installed_package_resources_dir() / rel


def resolve_config_file(path: str | Path) -> Path:
    """Resolve a config file path the way the rest of the app resolves its files.

    An absolute or rooted path (or ``~``) is used as given. A relative path is looked up in the
    writable app-support base first (a user's own copy), then in the bundled resources,
    so ``config/transcription_vocabulary.yaml`` is found from any working directory in a
    checkout, a pipx/pip install and the packaged app. When neither holds the file, the
    path is returned as given (relative to the cwd), so an explicit override that points
    at a cwd-relative file keeps working and a missing file is reported under its own name.
    """
    given = Path(path).expanduser()
    if given.anchor:
        return given
    for candidate in (resolve_app_path(given), resolve_app_resource(given)):
        if candidate.exists():
            return candidate
    return given


def ensure_app_support_tree() -> None:
    """Create the standard writable subdirectories under the app-support base."""
    base = resolve_app_support()
    for subdir in (
        # App-support scoped (under resolve_app_support()), not repo-root VNX governance.
        ".vnx-data",
        ".vnx-data/audit",
        "config",
        "config/presets",
        "data",
        "data/sessions",
        "data/reports",
        "data/clients",
        "data/profile",
        "data/logs",
        "data/samples",
        "data/feedback",
    ):
        (base / subdir).mkdir(parents=True, exist_ok=True)


def _seed_file(src: Path, dst: Path) -> None:
    """Copy ``src`` to ``dst`` if ``dst`` does not already exist."""
    if dst.exists():
        return
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_bytes(src.read_bytes())


def seed_app_support_defaults() -> None:
    """Copy bundled default config/data into the writable app-support tree.

    Idempotent: existing files are preserved so user edits are not overwritten.
    This is a no-op in a dev/editable checkout because config/data already live
    in the repo; a frozen ``.app`` and a normal installed package both seed from
    their respective bundled ``_resources``/``Contents/Resources`` tree.
    """
    if is_frozen_app():
        resources = _bundle_resources_dir()
    elif _find_repo_root() is None:
        resources = _installed_package_resources_dir()
    else:
        return
    app_support = resolve_app_support()
    # Only files a user may edit are seeded. Product files (detection routes, phases, model lists,
    # prices, sample data) are read from the bundle via resolve_app_resource(), so an upgrade
    # reaches the user; a copy seeded at first install would shadow it.
    rel_paths = ("config/presets",)
    for rel in rel_paths:
        src = resources / rel
        if not src.exists():
            continue
        dst = app_support / rel
        if src.is_dir():
            for child in src.rglob("*"):
                if child.is_file():
                    _seed_file(child, dst / child.relative_to(src))
        else:
            _seed_file(src, dst)
