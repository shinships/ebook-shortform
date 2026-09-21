import sqlite3
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from ebook_translator.job_store import (
    DeliveryState,
    InvalidJobStateError,
    JobStatus,
    LockNotAvailableError,
    RetryDecision,
    RetryPolicy,
    SQLiteJobStore,
    SQLiteResourceLock,
    RenewableLockGuard,
    calculate_backoff,
    classify_retry,
)


class JobStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "jobs.sqlite"
        self.now = datetime.now(timezone.utc)
        self.store = SQLiteJobStore(
            self.db_path,
            retry_policy=RetryPolicy(
                max_attempts=2,
                base_backoff_seconds=1,
                max_backoff_seconds=5,
            ),
            clock=lambda: self.now,
        )

    def tearDown(self) -> None:
        self.store.close()
        self.temp_dir.cleanup()

    def test_enqueue_is_idempotent_and_persists_json(self) -> None:
        first = self.store.enqueue("summarize", {"book": "a", "flags": [1, 2]}, dedupe_key="upload:1")
        duplicate = self.store.enqueue("other", {"ignored": True}, "upload:1")

        self.assertEqual(first.id, duplicate.id)
        self.assertEqual(first.dedupe_key, "upload:1")
        self.assertEqual(self.store.get(first.id).payload, {"book": "a", "flags": [1, 2]})
        claimed = self.store.claim_next()
        completed = self.store.complete(
            claimed.id,
            output_metadata={"path": "output/book.epub"},
            delivery_state=DeliveryState.DELIVERED,
            claim_token=claimed.claim_token,
        )
        self.assertEqual(completed.output_metadata, {"path": "output/book.epub"})
        self.assertEqual(completed.delivery_state, DeliveryState.DELIVERED)

        conn = sqlite3.connect(self.db_path)
        self.assertEqual(conn.execute("PRAGMA journal_mode").fetchone()[0].lower(), "wal")
        self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 2)
        conn.close()

    def test_claim_and_retry_are_transactional_and_bounded(self) -> None:
        job = self.store.enqueue("summarize", {}, "upload:2")
        claimed = self.store.claim_next(worker_id="worker-a")
        self.assertEqual(claimed.id, job.id)
        self.assertEqual(claimed.attempts, 1)

        retry = self.store.fail(
            job.id,
            TimeoutError("upstream timeout"),
            claim_token=claimed.claim_token,
            backoff_seconds=999,
        )
        self.assertEqual(retry.status, JobStatus.RETRY)
        self.assertEqual(retry.backoff_seconds, 5)
        self.assertIsNone(self.store.claim_next())

        self.now += timedelta(seconds=6)

        claimed_again = self.store.claim_next()
        self.assertEqual(claimed_again.attempts, 2)
        final = self.store.fail(job.id, TimeoutError("again"), claim_token=claimed_again.claim_token)
        self.assertEqual(final.status, JobStatus.FAILED)

    def test_startup_recovery_requires_explicit_requeue(self) -> None:
        job = self.store.enqueue("summarize", {}, "upload:3")
        claimed = self.store.claim_next()
        self.assertEqual(claimed.id, job.id)
        self.store.close()

        reopened = SQLiteJobStore(self.db_path)
        recovered = reopened.get(job.id)
        self.assertEqual(recovered.status, JobStatus.NEEDS_REVIEW)
        self.assertEqual(recovered.attempts, 1)
        self.assertIsNone(reopened.claim_next())
        resumed = reopened.requeue(job.id)
        self.assertEqual(resumed.status, JobStatus.QUEUED)
        reopened.close()

    def test_cancel_only_allowed_states(self) -> None:
        queued = self.store.enqueue("summarize", {}, "upload:4")
        self.assertEqual(self.store.cancel(queued.id).status, JobStatus.CANCELED)

        running = self.store.enqueue("summarize", {}, "upload:5")
        claimed = self.store.claim_next()
        self.assertEqual(claimed.id, running.id)
        with self.assertRaises(InvalidJobStateError):
            self.store.cancel(running.id)

    def test_retry_helpers_fail_closed_and_cap_delay(self) -> None:
        self.assertEqual(classify_retry(TimeoutError()), RetryDecision.RETRY)
        self.assertEqual(classify_retry(ValueError("bad payload")), RetryDecision.FAIL)
        self.assertEqual(calculate_backoff(99, base_seconds=2, max_seconds=5), 5)

    def test_manual_retry_requires_transient_failure(self) -> None:
        transient = self.store.enqueue("summarize", {}, "upload:6", max_attempts=1)
        claimed = self.store.claim_next()
        self.store.fail(transient.id, TimeoutError("upstream timeout"), claim_token=claimed.claim_token)
        retried = self.store.retry_failed(transient.id)
        self.assertEqual(retried.status, JobStatus.RETRY)
        self.assertEqual(retried.attempts, 1)
        self.assertEqual(retried.max_attempts, 2)

        permanent = self.store.enqueue("summarize", {}, "upload:7", max_attempts=1)
        claimed = self.store.claim_next()
        self.store.fail(permanent.id, ValueError("invalid input"), claim_token=claimed.claim_token)
        with self.assertRaises(InvalidJobStateError):
            self.store.retry_failed(permanent.id)

    def test_unknown_delivery_requires_review_and_recovery_is_audited(self) -> None:
        job = self.store.enqueue("summarize", {}, "upload:8", max_attempts=1)
        claimed = self.store.claim_next()
        self.store.set_delivery_state(
            job.id, DeliveryState.SENDING, claim_token=claimed.claim_token
        )
        self.assertEqual(self.store.recover_interrupted(), 1)
        recovered = self.store.get(job.id)
        self.assertEqual(recovered.status, JobStatus.NEEDS_REVIEW)
        self.assertEqual(recovered.delivery_state, DeliveryState.UNKNOWN)
        with self.assertRaises(InvalidJobStateError):
            self.store.requeue(job.id)

        reviewed = self.store.review_delivery(job.id)
        self.assertEqual(reviewed.delivery_state, DeliveryState.PENDING)
        retried = self.store.requeue(job.id)
        self.assertEqual(retried.attempts, 1)
        self.assertEqual(retried.max_attempts, 2)
        event_types = [event.event_type for event in self.store.list_events(job.id)]
        self.assertIn("enqueue", event_types)
        self.assertIn("claim", event_types)
        self.assertIn("recover", event_types)
        self.assertIn("delivery", event_types)
        self.assertIn("retry", event_types)

    def test_failed_retry_preserves_attempts_and_adds_one_manual_budget(self) -> None:
        job = self.store.enqueue("summarize", {}, "upload:9", max_attempts=2)
        claimed = self.store.claim_next()
        self.store.fail(job.id, ValueError("bad input"), claim_token=claimed.claim_token)
        with self.assertRaises(InvalidJobStateError):
            self.store.retry_failed(job.id)

        transient = self.store.enqueue("summarize", {}, "upload:10", max_attempts=1)
        claimed = self.store.claim_next()
        self.store.fail(transient.id, TimeoutError("timeout"), claim_token=claimed.claim_token)
        result = self.store.retry_failed(transient.id)
        self.assertEqual(result.attempts, 1)
        self.assertEqual(result.max_attempts, 2)


class ResourceLockTests(unittest.TestCase):
    def test_single_instance_and_lease_recovery(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db_path = Path(temp_dir) / "locks.sqlite"
            first = SQLiteResourceLock(db_path, "pipeline", lease_seconds=60)
            second = SQLiteResourceLock(db_path, "pipeline", lease_seconds=60)
            self.assertTrue(first.acquire())
            self.assertFalse(second.acquire())
            with self.assertRaises(LockNotAvailableError):
                second.require(timeout=0)
            first.release()
            self.assertTrue(second.acquire())
            second.close()
            first.close()

    def test_renewable_guard_reports_lost_lease(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db_path = Path(temp_dir) / "locks.sqlite"
            first = SQLiteResourceLock(db_path, "pipeline", lease_seconds=1)
            second = SQLiteResourceLock(db_path, "pipeline", lease_seconds=1)
            self.assertTrue(first.acquire())
            guard = RenewableLockGuard(first, refresh_interval=0.05)
            with self.assertRaises(Exception):
                with guard:
                    self.assertTrue(first.held)
                    first.release()
                    self.assertTrue(second.acquire())
                    time.sleep(0.06)
            second.close()
            first.close()


if __name__ == "__main__":
    unittest.main()
