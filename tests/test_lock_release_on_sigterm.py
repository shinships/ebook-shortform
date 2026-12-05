"""Restart bot (SIGTERM) phải nhả khóa instance ngay, không chờ hết lease."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from ebook_translator.job_store import SQLiteResourceLock

HOLDER = """
import sys, time
sys.path.insert(0, {src!r})
from ebook_translator.job_store import SQLiteResourceLock, exit_cleanly_on_signals
exit_cleanly_on_signals()
lock = SQLiteResourceLock({db!r}, "bot", lease_seconds=120)
assert lock.acquire()
try:
    print("held", flush=True)
    while True:
        lock.refresh()
        time.sleep(0.01)
finally:
    lock.close()
"""


class LockReleaseOnSigtermTests(unittest.TestCase):
    def test_sigterm_releases_lock_immediately(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = str(Path(tmp) / "jobs.db")
            proc = subprocess.Popen(
                [sys.executable, "-c", HOLDER.format(src=str(ROOT / "src"), db=db)],
                stdout=subprocess.PIPE, text=True,
            )
            try:
                self.assertEqual(proc.stdout.readline().strip(), "held")
                other = SQLiteResourceLock(db, "bot", lease_seconds=120)
                self.assertFalse(other.acquire())
                os.kill(proc.pid, signal.SIGTERM)
                self.assertEqual(proc.wait(timeout=10), 128 + signal.SIGTERM)
                self.assertTrue(other.acquire())
                other.close()
            finally:
                if proc.poll() is None:
                    proc.kill()
                proc.stdout.close()


if __name__ == "__main__":
    unittest.main()
