#!/usr/bin/env python3
"""Hold the shared SQLite processing lock for a parent shell process."""

from __future__ import annotations

import argparse
import signal
import sys
import time
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_DIR / "src"))

from ebook_translator.job_store import SQLiteResourceLock  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=PROJECT_DIR / "logs" / "telegram_jobs.sqlite3")
    parser.add_argument("--name", default="ebook-processing")
    parser.add_argument("--lease-seconds", type=float, default=24 * 60 * 60)
    parser.add_argument("--ready-file", type=Path, required=True)
    args = parser.parse_args()

    lock = SQLiteResourceLock(args.db, args.name, lease_seconds=args.lease_seconds)
    if not lock.acquire():
        return 2

    def stop(_signum: int, _frame: object) -> None:
        lock.close()
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        args.ready_file.parent.mkdir(parents=True, exist_ok=True)
        args.ready_file.write_text("ready", encoding="utf-8")
        while True:
            # Refresh far ahead of expiry.  A long lease is deliberately used
            # because renderer children are not supervised after parent death.
            time.sleep(max(1.0, min(args.lease_seconds / 3, 300.0)))
            if not lock.refresh():
                return 2
    finally:
        lock.close()


if __name__ == "__main__":
    raise SystemExit(main())
