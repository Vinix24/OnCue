"""Import every module under ``oncue.server`` and ``oncue.core``; used by the Windows CI smoke job.

A top-level Unix-only import (``fcntl``, ``resource``, ...) fails here instead of on a user's laptop.
"""

from __future__ import annotations

import importlib
import pkgutil
import sys

PACKAGES = ("oncue.server", "oncue.core")

# Not macOS-only: importing this entry point starts the server (``sys.exit(serve_or_report())``
# at import time), so it cannot be imported as a smoke check. Its import chain is covered
# by ``oncue.server.main``. Nothing under these packages is macOS-only by design today.
SKIP: dict[str, str] = {
    "oncue.server.__main__": "entry point, runs the server at import time",
}

# Modules that need an optional extra by design: (extra, importable package that proves it is installed).
# They are skipped only when that package is not importable; with the extra installed they are imported.
# ``oncue.server.app`` must never be listed here: it has to import without any extra.
NEEDS_EXTRA: dict[str, tuple[str, str]] = {
    "oncue.core.llm_client": ("detector", "instructor"),
    "oncue.core.llm_routing": ("detector", "instructor"),
}


def extra_missing(name: str) -> str | None:
    """The reason to skip ``name``: its extra's package is not importable; ``None`` when it should import."""
    if name not in NEEDS_EXTRA:
        return None
    extra, package = NEEDS_EXTRA[name]
    try:
        importlib.import_module(package)
    except ImportError:
        return f"needs extra {extra} ({package} is not installed)"
    return None


def main() -> int:
    failures: list[str] = []
    count = 0
    for package_name in PACKAGES:
        package = importlib.import_module(package_name)
        names = [package_name] + [
            info.name for info in pkgutil.walk_packages(package.__path__, prefix=package_name + ".")
        ]
        for name in names:
            if name in SKIP:
                print(f"skip {name}: {SKIP[name]}")
                continue
            reason = extra_missing(name)
            if reason is not None:
                print(f"skip {name}: {reason}")
                continue
            try:
                importlib.import_module(name)
                count += 1
            except Exception as exc:  # report every failure, not just the first
                failures.append(f"{name}: {type(exc).__name__}: {exc}")
    for line in failures:
        print(f"FAIL {line}", file=sys.stderr)
    print(f"imported {count} modules, {len(failures)} failed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
