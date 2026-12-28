"""Cron-friendly data-retention auto-purge.

Reads ``DATA_RETENTION_DAYS`` and purges all sessions older than the retention
window via the existing ``purge_before_date``. No-op (exit 0) when retention is
disabled. Default is a dry run; pass ``--confirm`` to actually delete.

Usage:
    .venv/bin/python scripts/retention_purge.py [--confirm]
"""

from __future__ import annotations

import argparse
import sys
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from purge_session import purge_before_date, purge_trash  # noqa: E402

from oncue.core.retention import (  # noqa: E402
    resolve_retention_days,
    retention_cutoff,
)


def main() -> int:
    parser = argparse.ArgumentParser(description="Data-retention auto-purge")
    parser.add_argument(
        "--confirm",
        action="store_true",
        help="Actually delete (default: dry run)",
    )
    args = parser.parse_args()

    now = datetime.now(UTC)
    cutoff = retention_cutoff(now)
    mode = "[LIVE]" if args.confirm else "[DRY-RUN]"
    try:
        if cutoff is None:
            # The trash has its own 30-day expiry, independent of the global retention window.
            print(
                f"Retention disabled (DATA_RETENTION_DAYS={resolve_retention_days()}); "
                "expiring the trash only."
            )
            totals = purge_trash(now, dry_run=not args.confirm)
        else:
            print(f"{mode} Retention purge: sessions started before {cutoff.isoformat()}")
            totals = purge_before_date(cutoff, dry_run=not args.confirm, trash_now=now)
    except OSError as exc:
        print(f"[!] Retention purge failed: {exc}", file=sys.stderr)
        return 1
    for key, count in totals.items():
        print(f"  {key}: {count}")
    return int(totals["failed_sessions"] > 0)


if __name__ == "__main__":
    raise SystemExit(main())
