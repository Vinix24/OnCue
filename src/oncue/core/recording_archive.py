"""Validate a ZIP export from the central directory alone, then extract it only if it passed."""

from __future__ import annotations

import os
import posixpath
import re
import stat
import unicodedata
import zipfile
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from oncue.core.config import ArchiveLimits

_DRIVE = re.compile(r"^[A-Za-z]:")


RefusalReason = StrEnum(
    "RefusalReason",
    "NOT_A_ZIP UNSAFE_NAME NON_REGULAR_MEMBER ENCRYPTED TOO_MANY_MEMBERS MEMBER_TOO_LARGE TOTAL_TOO_LARGE "
    "RATIO_TOO_HIGH DUPLICATE_PATH TARGET_NOT_EMPTY EXTRACT_FAILED",
)  # each value is the lowercase member name, e.g. "not_a_zip"


@dataclass(frozen=True)
class ArchiveRefusal:
    reason: RefusalReason
    detail: str = ""


class ArchiveRefusedError(Exception):
    """Raised by ``extract_archive``; ``args[0]`` is the ``ArchiveRefusal``."""


@dataclass(frozen=True)
class ArchiveMember:
    name: str
    size: int
    is_dir: bool


ArchiveListing = tuple[ArchiveMember, ...]


def _safe_name(name: str) -> str | None:
    if not name or "\x00" in name or "\\" in name or name.startswith("/") or _DRIVE.match(name):
        return None
    norm = posixpath.normpath(name)
    return None if ".." in name.split("/") or norm in (".", "..") else norm


def validate_archive(path: str | Path, limits: ArchiveLimits | None = None) -> ArchiveListing | ArchiveRefusal:
    """Check every member of the ZIP at ``path`` against ``limits``; nothing is extracted."""
    limits = limits or ArchiveLimits.from_env()
    try:
        with zipfile.ZipFile(path) as zf:
            infos = zf.infolist()
    except (zipfile.BadZipFile, OSError, EOFError, ValueError, NotImplementedError) as exc:
        return ArchiveRefusal(RefusalReason.NOT_A_ZIP, f"{type(exc).__name__}: {exc}")
    if len(infos) > limits.max_members:
        return ArchiveRefusal(RefusalReason.TOO_MANY_MEMBERS, f"{len(infos)} > {limits.max_members}")
    members: list[ArchiveMember] = []
    seen: set[str] = set()
    total = 0
    for info in infos:
        # ZipInfo cuts filename at the first NUL; orig_filename keeps what the archive holds.
        norm = None if "\x00" in info.orig_filename else _safe_name(info.filename)
        if norm is None:
            return ArchiveRefusal(RefusalReason.UNSAFE_NAME, repr(info.filename))
        mode, is_dir, shown = info.external_attr >> 16, info.filename.endswith("/"), repr(info.filename)
        regular = not stat.S_IFMT(mode) or (stat.S_ISDIR(mode) if is_dir else stat.S_ISREG(mode))
        if not regular:
            return ArchiveRefusal(RefusalReason.NON_REGULAR_MEMBER, shown)
        if info.flag_bits & 0x1:
            return ArchiveRefusal(RefusalReason.ENCRYPTED, shown)
        if info.file_size > limits.max_file_bytes:
            return ArchiveRefusal(RefusalReason.MEMBER_TOO_LARGE, shown)
        if info.file_size > max(info.compress_size, 1) * limits.max_ratio:
            return ArchiveRefusal(RefusalReason.RATIO_TOO_HIGH, shown)
        total += info.file_size
        if total > limits.max_total_bytes:
            return ArchiveRefusal(RefusalReason.TOTAL_TOO_LARGE, f"> {limits.max_total_bytes}")
        key = unicodedata.normalize("NFC", norm).casefold()
        if key in seen:
            return ArchiveRefusal(RefusalReason.DUPLICATE_PATH, shown)
        seen.add(key)
        members.append(ArchiveMember(norm, info.file_size, is_dir))
    return tuple(members)


def _fail(reason: RefusalReason, detail: str) -> ArchiveRefusedError:
    return ArchiveRefusedError(ArchiveRefusal(reason, detail))


def extract_archive(
    path: str | Path, listing: ArchiveListing, target: str | Path, limits: ArchiveLimits | None = None
) -> None:
    """Extract ``listing`` into the empty folder ``target``; on failure remove only what this call wrote."""
    root = Path(target)
    if not root.is_dir() or any(root.iterdir()):
        raise _fail(RefusalReason.TARGET_NOT_EMPTY, str(root))
    fresh = validate_archive(path, limits)
    if fresh != listing:
        stale = ArchiveRefusal(RefusalReason.EXTRACT_FAILED, "archive no longer matches the validated listing")
        raise ArchiveRefusedError(fresh if isinstance(fresh, ArchiveRefusal) else stale)
    real_root = root.resolve()
    files: list[Path] = []
    dirs: list[Path] = []

    def make_dir(d: Path) -> None:
        if d != real_root and not d.exists():
            make_dir(d.parent)
            d.mkdir()
            dirs.append(d)

    try:
        with zipfile.ZipFile(path) as zf:
            for member, info in zip(listing, zf.infolist(), strict=True):
                dest = real_root / member.name
                if not dest.resolve().is_relative_to(real_root) or dest.parent.resolve() != dest.parent:
                    raise _fail(RefusalReason.UNSAFE_NAME, member.name)
                if member.is_dir:
                    make_dir(dest)
                    continue
                make_dir(dest.parent)
                written = 0
                with zf.open(info) as src:
                    fd = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
                    files.append(dest)
                    with os.fdopen(fd, "wb") as out:
                        while chunk := src.read(1 << 20):
                            written += len(chunk)
                            if written > member.size:
                                raise _fail(RefusalReason.MEMBER_TOO_LARGE, member.name)
                            out.write(chunk)
    except Exception as exc:
        for f in reversed(files):
            f.unlink(missing_ok=True)
        for d in reversed(dirs):
            d.rmdir()
        if isinstance(exc, ArchiveRefusedError):
            raise
        raise _fail(RefusalReason.EXTRACT_FAILED, f"{type(exc).__name__}: {exc}") from exc
