"""Durable job and locking primitives backed by SQLite.

This module deliberately has no knowledge of Telegram or of any particular
worker.  It provides the small state machine those integrations can build on:

* enqueue is idempotent on ``source_key``;
* claiming is a single SQLite transaction;
* a process restart moves interrupted work to ``needs_review`` rather than
  silently running it twice; and
* resource locks are lease based, so a crashed process cannot hold a lock
  forever.

Only the Python standard library is used here.
"""

from __future__ import annotations

import json
import math
import random
import secrets
import sqlite3
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Callable


SCHEMA_VERSION = 2
DEFAULT_BUSY_TIMEOUT_MS = 5_000
DEFAULT_MAX_ATTEMPTS = 3
MANUAL_RETRY_BUDGET = 1
DEFAULT_BACKOFF_SECONDS = 30.0
DEFAULT_MAX_BACKOFF_SECONDS = 3_600.0
RECOVERY_ERROR = "Interrupted while running; manual review required"


class JobStatus(str, Enum):
    QUEUED = "queued"
    RUNNING = "running"
    RETRY = "retry"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELED = "canceled"
    NEEDS_REVIEW = "needs_review"


class DeliveryState(str, Enum):
    PENDING = "pending"
    SENDING = "sending"
    DELIVERED = "delivered"
    FAILED = "failed"
    UNKNOWN = "unknown"
    NOT_REQUIRED = "not_required"


class RetryDecision(str, Enum):
    RETRY = "retry"
    FAIL = "fail"


class JobStoreError(RuntimeError):
    """Base class for job-store errors."""


class JobNotFoundError(JobStoreError):
    pass


class InvalidJobStateError(JobStoreError):
    pass


class LockNotAvailableError(JobStoreError):
    pass


class LockNotHeldError(JobStoreError):
    pass


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _as_utc(value: datetime | str | None, *, default: datetime | None = None) -> datetime:
    if value is None:
        value = default if default is not None else _utc_now()
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _timestamp(value: datetime | str | None = None) -> str:
    return _as_utc(value).isoformat(timespec="microseconds")


def _parse_timestamp(value: str | None) -> datetime | None:
    if value is None:
        return None
    return _as_utc(value)


def _json_dumps(value: Any, *, field: str) -> str:
    try:
        return json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field} must be JSON serializable") from exc


def _json_loads(value: str | None, *, field: str) -> Any:
    if value is None:
        return None
    try:
        return json.loads(value)
    except json.JSONDecodeError as exc:
        raise JobStoreError(f"Corrupt JSON in {field}") from exc


def _error_text(error: BaseException | str) -> str:
    if isinstance(error, str):
        return error
    message = str(error)
    return f"{type(error).__name__}: {message}" if message else type(error).__name__


def _status_code(error: BaseException) -> int | None:
    for name in ("status_code", "status", "http_status"):
        value = getattr(error, name, None)
        if isinstance(value, int):
            return value
    response = getattr(error, "response", None)
    value = getattr(response, "status_code", None)
    return value if isinstance(value, int) else None


def classify_retry(error: BaseException | str) -> RetryDecision:
    """Classify an error conservatively for bounded retries.

    Unknown exceptions fail closed.  Callers can explicitly override the
    decision when a domain-specific error is known to be transient.
    """

    if isinstance(error, str):
        text = error.lower()
        return (
            RetryDecision.RETRY
            if any(
                token in text
                for token in (
                    "timed out",
                    "timeout",
                    "temporarily unavailable",
                    "service unavailable",
                    "rate limit",
                    "connectionerror",
                    "brokenpipeerror",
                    "database is locked",
                    "processing lock",
                )
            )
            else RetryDecision.FAIL
        )

    explicit = getattr(error, "retryable", None)
    if isinstance(explicit, bool):
        return RetryDecision.RETRY if explicit else RetryDecision.FAIL

    code = _status_code(error)
    if code is not None:
        return RetryDecision.RETRY if code in {408, 425, 429} or code >= 500 else RetryDecision.FAIL

    if isinstance(error, (TimeoutError, ConnectionError, BrokenPipeError)):
        return RetryDecision.RETRY
    if isinstance(error, sqlite3.OperationalError):
        text = str(error).lower()
        return RetryDecision.RETRY if "locked" in text or "busy" in text else RetryDecision.FAIL

    text = str(error).lower()
    return (
        RetryDecision.RETRY
        if any(token in text for token in ("timed out", "timeout", "temporarily unavailable", "rate limit"))
        else RetryDecision.FAIL
    )


def is_retryable_error(error: BaseException | str) -> bool:
    """Return whether ``error`` is safe to send through the retry path."""

    return classify_retry(error) is RetryDecision.RETRY


def calculate_backoff(
    attempt: int,
    *,
    base_seconds: float = DEFAULT_BACKOFF_SECONDS,
    max_seconds: float = DEFAULT_MAX_BACKOFF_SECONDS,
    jitter_ratio: float = 0.0,
    random_fn: Callable[[], float] | None = None,
) -> float:
    """Calculate an exponential delay with a hard upper bound.

    ``attempt`` is one-based.  Optional jitter is bounded to +/- the given
    ratio and is useful when several workers become eligible at once.
    """

    if attempt < 1:
        raise ValueError("attempt must be >= 1")
    if (
        not math.isfinite(base_seconds)
        or not math.isfinite(max_seconds)
        or base_seconds < 0
        or max_seconds < 0
        or base_seconds > max_seconds
    ):
        raise ValueError("backoff bounds are invalid")
    if not 0 <= jitter_ratio <= 1:
        raise ValueError("jitter_ratio must be between 0 and 1")

    delay = min(max_seconds, base_seconds * (2 ** (attempt - 1)))
    if jitter_ratio:
        source = random_fn or random.random
        delay *= 1 + ((source() * 2) - 1) * jitter_ratio
        delay = max(0.0, min(max_seconds, delay))
    return delay


@dataclass(frozen=True, slots=True)
class Job:
    id: str
    job_type: str
    payload: Any
    source_key: str
    status: JobStatus
    attempts: int
    max_attempts: int
    created_at: datetime
    updated_at: datetime
    available_at: datetime
    backoff_seconds: float
    last_error: str | None
    output_metadata: Any
    delivery_state: DeliveryState
    started_at: datetime | None = None
    finished_at: datetime | None = None
    claimed_at: datetime | None = None
    claim_token: str | None = None
    worker_id: str | None = None

    @property
    def job_id(self) -> str:
        return self.id

    @property
    def dedupe_key(self) -> str:
        return self.source_key

    @property
    def type(self) -> str:
        """Short alias for integrations that call the type field ``type``."""

        return self.job_type


@dataclass(frozen=True, slots=True)
class JobEvent:
    id: int
    job_id: str
    event_type: str
    created_at: datetime
    details: Any


@dataclass(frozen=True, slots=True)
class RetryPolicy:
    max_attempts: int = DEFAULT_MAX_ATTEMPTS
    base_backoff_seconds: float = DEFAULT_BACKOFF_SECONDS
    max_backoff_seconds: float = DEFAULT_MAX_BACKOFF_SECONDS
    jitter_ratio: float = 0.0

    def __post_init__(self) -> None:
        if self.max_attempts < 1:
            raise ValueError("max_attempts must be >= 1")
        if (
            not math.isfinite(self.base_backoff_seconds)
            or not math.isfinite(self.max_backoff_seconds)
            or self.base_backoff_seconds < 0
            or self.max_backoff_seconds < self.base_backoff_seconds
        ):
            raise ValueError("backoff bounds are invalid")
        if not 0 <= self.jitter_ratio <= 1:
            raise ValueError("jitter_ratio must be between 0 and 1")

    def delay_for(self, attempt: int) -> float:
        return calculate_backoff(
            attempt,
            base_seconds=self.base_backoff_seconds,
            max_seconds=self.max_backoff_seconds,
            jitter_ratio=self.jitter_ratio,
        )


def _configure_connection(conn: sqlite3.Connection, busy_timeout_ms: int) -> None:
    conn.row_factory = sqlite3.Row
    conn.execute(f"PRAGMA busy_timeout = {int(busy_timeout_ms)}")
    conn.execute("PRAGMA foreign_keys = ON")
    # WAL is persistent per database. SQLite returns "memory" for in-memory
    # databases, which is fine for unit tests and still keeps the connection
    # valid.
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA synchronous = NORMAL")


def _migrate(conn: sqlite3.Connection) -> None:
    """Apply additive migrations atomically and refuse newer schemas."""

    current = int(conn.execute("PRAGMA user_version").fetchone()[0])
    if current > SCHEMA_VERSION:
        raise JobStoreError(
            f"Database schema version {current} is newer than supported version {SCHEMA_VERSION}"
        )

    conn.execute("BEGIN EXCLUSIVE")
    try:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS schema_migrations (
                version INTEGER PRIMARY KEY,
                applied_at TEXT NOT NULL
            )
            """
        )
        if current < 1:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS jobs (
                    id TEXT PRIMARY KEY,
                    job_type TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    source_key TEXT NOT NULL UNIQUE,
                    status TEXT NOT NULL CHECK (status IN (
                        'queued', 'running', 'retry', 'succeeded',
                        'failed', 'canceled', 'needs_review'
                    )),
                    attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
                    max_attempts INTEGER NOT NULL CHECK (max_attempts >= 1),
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    available_at TEXT NOT NULL,
                    backoff_seconds REAL NOT NULL DEFAULT 0 CHECK (backoff_seconds >= 0),
                    started_at TEXT,
                    finished_at TEXT,
                    claimed_at TEXT,
                    claim_token TEXT,
                    worker_id TEXT,
                    last_error TEXT,
                    output_metadata_json TEXT,
                    delivery_state TEXT NOT NULL DEFAULT 'pending' CHECK (delivery_state IN (
                        'pending', 'sending', 'delivered', 'failed', 'unknown', 'not_required'
                    ))
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_jobs_due ON jobs(status, available_at, created_at)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_jobs_claim_token ON jobs(claim_token)"
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS resource_locks (
                    name TEXT PRIMARY KEY,
                    owner_token TEXT NOT NULL,
                    acquired_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_resource_locks_expiry ON resource_locks(expires_at)"
            )
            conn.execute(
                "INSERT OR IGNORE INTO schema_migrations(version, applied_at) VALUES (?, ?)",
                (1, _timestamp()),
            )
            conn.execute("PRAGMA user_version = 1")
        if current < 2:
            # SQLite cannot alter a CHECK constraint in place.  Rebuild only
            # this small table, preserving every job and all durable fields.
            conn.execute(
                """
                CREATE TABLE jobs_v2 (
                    id TEXT PRIMARY KEY,
                    job_type TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    source_key TEXT NOT NULL UNIQUE,
                    status TEXT NOT NULL CHECK (status IN (
                        'queued', 'running', 'retry', 'succeeded',
                        'failed', 'canceled', 'needs_review'
                    )),
                    attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
                    max_attempts INTEGER NOT NULL CHECK (max_attempts >= 1),
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    available_at TEXT NOT NULL,
                    backoff_seconds REAL NOT NULL DEFAULT 0 CHECK (backoff_seconds >= 0),
                    started_at TEXT,
                    finished_at TEXT,
                    claimed_at TEXT,
                    claim_token TEXT,
                    worker_id TEXT,
                    last_error TEXT,
                    output_metadata_json TEXT,
                    delivery_state TEXT NOT NULL DEFAULT 'pending' CHECK (delivery_state IN (
                        'pending', 'sending', 'delivered', 'failed', 'unknown', 'not_required'
                    ))
                )
                """
            )
            conn.execute(
                """
                INSERT INTO jobs_v2(
                    id, job_type, payload_json, source_key, status, attempts,
                    max_attempts, created_at, updated_at, available_at,
                    backoff_seconds, started_at, finished_at, claimed_at,
                    claim_token, worker_id, last_error, output_metadata_json,
                    delivery_state
                )
                SELECT id, job_type, payload_json, source_key, status, attempts,
                    max_attempts, created_at, updated_at, available_at,
                    backoff_seconds, started_at, finished_at, claimed_at,
                    claim_token, worker_id, last_error, output_metadata_json,
                    delivery_state
                FROM jobs
                """
            )
            conn.execute("DROP TABLE jobs")
            conn.execute("ALTER TABLE jobs_v2 RENAME TO jobs")
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_jobs_due ON jobs(status, available_at, created_at)"
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_jobs_claim_token ON jobs(claim_token)")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS job_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    job_id TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
                    event_type TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    details_json TEXT
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_job_events_job ON job_events(job_id, id)"
            )
            conn.execute(
                "INSERT OR IGNORE INTO schema_migrations(version, applied_at) VALUES (?, ?)",
                (2, _timestamp()),
            )
            conn.execute("PRAGMA user_version = 2")
        conn.commit()
    except Exception:
        conn.rollback()
        raise


class SQLiteJobStore:
    """A small durable job state machine using one SQLite database."""

    def __init__(
        self,
        db_path: str | Path,
        *,
        busy_timeout_ms: int = DEFAULT_BUSY_TIMEOUT_MS,
        retry_policy: RetryPolicy | None = None,
        clock: Callable[[], datetime] = _utc_now,
        recover_interrupted: bool = True,
    ) -> None:
        if busy_timeout_ms < 0:
            raise ValueError("busy_timeout_ms must be >= 0")
        self.db_path = str(db_path)
        self._busy_timeout_ms = busy_timeout_ms
        self._clock = clock
        self.retry_policy = retry_policy or RetryPolicy()
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(
            self.db_path,
            timeout=busy_timeout_ms / 1000,
            isolation_level=None,
            check_same_thread=False,
        )
        _configure_connection(self._conn, busy_timeout_ms)
        _migrate(self._conn)
        if recover_interrupted:
            self.recover_interrupted()

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None  # type: ignore[assignment]

    def __enter__(self) -> SQLiteJobStore:
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()

    def _now(self) -> datetime:
        return _as_utc(self._clock())

    def _begin(self) -> None:
        self._conn.execute("BEGIN IMMEDIATE")

    def _row_to_job(self, row: sqlite3.Row) -> Job:
        try:
            return Job(
                id=row["id"],
                job_type=row["job_type"],
                payload=_json_loads(row["payload_json"], field="payload_json"),
                source_key=row["source_key"],
                status=JobStatus(row["status"]),
                attempts=row["attempts"],
                max_attempts=row["max_attempts"],
                created_at=_as_utc(row["created_at"]),
                updated_at=_as_utc(row["updated_at"]),
                available_at=_as_utc(row["available_at"]),
                backoff_seconds=float(row["backoff_seconds"]),
                last_error=row["last_error"],
                output_metadata=_json_loads(row["output_metadata_json"], field="output_metadata_json"),
                delivery_state=DeliveryState(row["delivery_state"]),
                started_at=_parse_timestamp(row["started_at"]),
                finished_at=_parse_timestamp(row["finished_at"]),
                claimed_at=_parse_timestamp(row["claimed_at"]),
                claim_token=row["claim_token"],
                worker_id=row["worker_id"],
            )
        except (KeyError, ValueError, TypeError) as exc:
            raise JobStoreError(f"Invalid job row {row['id']}") from exc

    def _row_to_event(self, row: sqlite3.Row) -> JobEvent:
        return JobEvent(
            id=int(row["id"]),
            job_id=row["job_id"],
            event_type=row["event_type"],
            created_at=_as_utc(row["created_at"]),
            details=_json_loads(row["details_json"], field="details_json"),
        )

    def _record_event(
        self,
        job_id: str,
        event_type: str,
        details: Any = None,
        *,
        created_at: datetime | str | None = None,
    ) -> None:
        self._conn.execute(
            """
            INSERT INTO job_events(job_id, event_type, created_at, details_json)
            VALUES (?, ?, ?, ?)
            """,
            (
                job_id,
                event_type,
                _timestamp(created_at),
                None if details is None else _json_dumps(details, field="event details"),
            ),
        )

    def list_events(self, job_id: str, *, limit: int = 100) -> list[JobEvent]:
        if limit < 1:
            raise ValueError("limit must be >= 1")
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM job_events WHERE job_id = ? ORDER BY id ASC LIMIT ?",
                (job_id, min(limit, 1_000)),
            ).fetchall()
        return [self._row_to_event(row) for row in rows]

    def get(self, job_id: str) -> Job | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        return self._row_to_job(row) if row else None

    def get_by_source_key(self, source_key: str) -> Job | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM jobs WHERE source_key = ?", (source_key,)
            ).fetchone()
        return self._row_to_job(row) if row else None

    def get_by_id_prefix(self, prefix: str) -> Job | None:
        """Return a job by exact id or an unambiguous id prefix."""

        if not prefix or not isinstance(prefix, str):
            return None
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM jobs WHERE id = ? OR id LIKE ? ORDER BY created_at DESC LIMIT 2",
                (prefix, f"{prefix}%"),
            ).fetchall()
        if len(rows) != 1:
            return None
        return self._row_to_job(rows[0])

    def list_jobs(
        self,
        *,
        limit: int = 20,
        statuses: set[JobStatus | str] | None = None,
    ) -> list[Job]:
        """List recent jobs for small administrative views."""

        if limit < 1:
            raise ValueError("limit must be >= 1")
        params: list[Any] = []
        where = ""
        if statuses:
            values = [JobStatus(status).value for status in statuses]
            placeholders = ", ".join("?" for _ in values)
            where = f"WHERE status IN ({placeholders})"
            params.extend(values)
        params.append(min(limit, 100))
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM jobs {where} ORDER BY created_at DESC LIMIT ?",
                params,
            ).fetchall()
        return [self._row_to_job(row) for row in rows]

    def count_by_status(self) -> dict[JobStatus, int]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT status, COUNT(*) AS count FROM jobs GROUP BY status"
            ).fetchall()
        return {JobStatus(row["status"]): int(row["count"]) for row in rows}

    def enqueue(
        self,
        job_type: str,
        payload: Any,
        source_key: str | None = None,
        *,
        dedupe_key: str | None = None,
        max_attempts: int | None = None,
        available_at: datetime | str | None = None,
        delivery_state: DeliveryState | str = DeliveryState.PENDING,
    ) -> Job:
        """Insert a job, or return the existing job for the same source key."""

        if not job_type or not isinstance(job_type, str):
            raise ValueError("job_type must be a non-empty string")
        if source_key is None:
            source_key = dedupe_key
        elif dedupe_key is not None and dedupe_key != source_key:
            raise ValueError("source_key and dedupe_key must match when both are supplied")
        if not source_key or not isinstance(source_key, str):
            raise ValueError("source_key must be a non-empty string")
        attempts_limit = max_attempts if max_attempts is not None else self.retry_policy.max_attempts
        if attempts_limit < 1:
            raise ValueError("max_attempts must be >= 1")
        try:
            state = DeliveryState(delivery_state)
        except ValueError as exc:
            raise ValueError(f"invalid delivery_state: {delivery_state}") from exc

        payload_json = _json_dumps(payload, field="payload")
        now = self._now()
        available = _as_utc(available_at, default=now)
        job_id = uuid.uuid4().hex
        timestamp = _timestamp(now)

        with self._lock:
            self._begin()
            try:
                inserted = self._conn.execute(
                    """
                    INSERT OR IGNORE INTO jobs(
                        id, job_type, payload_json, source_key, status, attempts,
                        max_attempts, created_at, updated_at, available_at,
                        backoff_seconds, delivery_state
                    ) VALUES (?, ?, ?, ?, ?, 0, ?, ?, ?, ?, 0, ?)
                    """,
                    (
                        job_id,
                        job_type,
                        payload_json,
                        source_key,
                        JobStatus.QUEUED.value,
                        attempts_limit,
                        timestamp,
                        timestamp,
                        _timestamp(available),
                        state.value,
                    ),
                )
                row = self._conn.execute(
                    "SELECT * FROM jobs WHERE source_key = ?", (source_key,)
                ).fetchone()
                if row is None:  # pragma: no cover - defensive against corruption
                    raise JobStoreError("enqueue did not produce a job")
                if inserted.rowcount == 1:
                    self._record_event(
                        row["id"],
                        "enqueue",
                        {"job_type": job_type, "source_key": source_key},
                        created_at=now,
                    )
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
        return self._row_to_job(row)

    def claim_next(self, *, worker_id: str | None = None) -> Job | None:
        """Atomically claim the oldest due queued/retry job."""

        now = self._now()
        now_text = _timestamp(now)
        claim_token = secrets.token_urlsafe(24)
        with self._lock:
            self._begin()
            try:
                row = self._conn.execute(
                    """
                    SELECT * FROM jobs
                    WHERE status IN (?, ?)
                      AND available_at <= ?
                      AND attempts < max_attempts
                      AND delivery_state NOT IN (?, ?)
                    ORDER BY available_at ASC, created_at ASC
                    LIMIT 1
                    """,
                    (
                        JobStatus.QUEUED.value,
                        JobStatus.RETRY.value,
                        now_text,
                        DeliveryState.UNKNOWN.value,
                        DeliveryState.SENDING.value,
                    ),
                ).fetchone()
                if row is None:
                    self._conn.commit()
                    return None

                updated = self._conn.execute(
                    """
                    UPDATE jobs
                    SET status = ?, attempts = attempts + 1, started_at = ?,
                        claimed_at = ?, claim_token = ?, worker_id = ?,
                        updated_at = ?
                    WHERE id = ?
                      AND status IN (?, ?)
                      AND available_at <= ?
                      AND delivery_state NOT IN (?, ?)
                    """,
                    (
                        JobStatus.RUNNING.value,
                        now_text,
                        now_text,
                        claim_token,
                        worker_id,
                        now_text,
                        row["id"],
                        JobStatus.QUEUED.value,
                        JobStatus.RETRY.value,
                        now_text,
                        DeliveryState.UNKNOWN.value,
                        DeliveryState.SENDING.value,
                    ),
                )
                if updated.rowcount != 1:  # pragma: no cover - BEGIN IMMEDIATE prevents this
                    self._conn.rollback()
                    return None
                claimed = self._conn.execute(
                    "SELECT * FROM jobs WHERE id = ?", (row["id"],)
                ).fetchone()
                self._record_event(
                    row["id"],
                    "claim",
                    {"attempt": claimed["attempts"], "worker_id": worker_id},
                    created_at=now,
                )
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
        return self._row_to_job(claimed)

    def complete(
        self,
        job_id: str,
        *,
        output_metadata: Any = None,
        delivery_state: DeliveryState | str | None = None,
        claim_token: str | None = None,
    ) -> Job:
        """Mark a running job successful, optionally checking its claim token."""

        metadata_json = None if output_metadata is None else _json_dumps(output_metadata, field="output_metadata")
        state = None if delivery_state is None else DeliveryState(delivery_state).value
        if state in {
            DeliveryState.SENDING.value,
            DeliveryState.UNKNOWN.value,
            DeliveryState.FAILED.value,
        }:
            raise InvalidJobStateError(f"cannot complete with delivery state {state}")
        now_text = _timestamp(self._now())
        with self._lock:
            self._begin()
            try:
                row = self._conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
                self._ensure_running(row, job_id, claim_token)
                if row["delivery_state"] in {
                    DeliveryState.SENDING.value,
                    DeliveryState.UNKNOWN.value,
                    DeliveryState.FAILED.value,
                }:
                    raise InvalidJobStateError(
                        f"job {job_id} has unconfirmed delivery state {row['delivery_state']}"
                    )
                self._conn.execute(
                    """
                    UPDATE jobs
                    SET status = ?, updated_at = ?, finished_at = ?,
                        output_metadata_json = COALESCE(?, output_metadata_json),
                        delivery_state = COALESCE(?, delivery_state),
                        claim_token = NULL, claimed_at = NULL, worker_id = NULL
                    WHERE id = ?
                    """,
                    (
                        JobStatus.SUCCEEDED.value,
                        now_text,
                        now_text,
                        metadata_json,
                        state,
                        job_id,
                    ),
                )
                result = self._conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
                if state is not None and row["delivery_state"] != state:
                    self._record_event(
                        job_id,
                        "delivery",
                        {"from": row["delivery_state"], "to": state},
                        created_at=now_text,
                    )
                self._record_event(
                    job_id,
                    "complete",
                    {"delivery_state": result["delivery_state"]},
                    created_at=self._now(),
                )
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
        return self._row_to_job(result)

    def fail(
        self,
        job_id: str,
        error: BaseException | str,
        *,
        retryable: bool | None = None,
        backoff_seconds: float | None = None,
        claim_token: str | None = None,
    ) -> Job:
        """Record a failure and either schedule a bounded retry or fail finally."""

        if backoff_seconds is not None and (
            not math.isfinite(backoff_seconds) or backoff_seconds < 0
        ):
            raise ValueError("backoff_seconds must be >= 0")
        if retryable is True:
            decision = RetryDecision.RETRY
        elif retryable is False:
            decision = RetryDecision.FAIL
        else:
            decision = classify_retry(error)
        error_text = _error_text(error)
        now = self._now()
        now_text = _timestamp(now)

        with self._lock:
            self._begin()
            try:
                row = self._conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
                self._ensure_running(row, job_id, claim_token)
                delivery_state = row["delivery_state"]
                if delivery_state == DeliveryState.SENDING.value:
                    self._conn.execute(
                        "UPDATE jobs SET delivery_state = ?, updated_at = ? WHERE id = ?",
                        (DeliveryState.UNKNOWN.value, now_text, job_id),
                    )
                    self._record_event(
                        job_id,
                        "delivery",
                        {"from": DeliveryState.SENDING.value, "to": DeliveryState.UNKNOWN.value},
                        created_at=now,
                    )
                    delivery_state = DeliveryState.UNKNOWN.value

                delivery_blocked = delivery_state == DeliveryState.UNKNOWN.value
                should_retry = (
                    decision is RetryDecision.RETRY
                    and row["attempts"] < row["max_attempts"]
                    and not delivery_blocked
                )
                if delivery_blocked:
                    delay = 0.0
                    status = JobStatus.NEEDS_REVIEW.value
                    available = now_text
                    finished = None
                elif should_retry:
                    delay = (
                        min(backoff_seconds, self.retry_policy.max_backoff_seconds)
                        if backoff_seconds is not None
                        else self.retry_policy.delay_for(row["attempts"])
                    )
                    status = JobStatus.RETRY.value
                    available = _timestamp(now + timedelta(seconds=delay))
                    finished = None
                else:
                    delay = 0.0
                    status = JobStatus.FAILED.value
                    available = now_text
                    finished = now_text
                self._conn.execute(
                    """
                    UPDATE jobs
                    SET status = ?, updated_at = ?, available_at = ?,
                        backoff_seconds = ?, finished_at = ?, last_error = ?,
                        claim_token = NULL, claimed_at = NULL, worker_id = NULL
                    WHERE id = ?
                    """,
                    (status, now_text, available, delay, finished, error_text, job_id),
                )
                result = self._conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
                self._record_event(
                    job_id,
                    "fail",
                    {"error": error_text, "status": status, "retryable": decision is RetryDecision.RETRY},
                    created_at=now,
                )
                if status == JobStatus.RETRY.value:
                    self._record_event(
                        job_id,
                        "retry",
                        {"available_at": available, "attempt": row["attempts"]},
                        created_at=now,
                    )
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
        return self._row_to_job(result)

    def cancel(self, job_id: str, *, reason: str | None = None) -> Job:
        """Cancel only queued, retry, or needs-review jobs."""

        now_text = _timestamp(self._now())
        error = f"Cancelled: {reason}" if reason else "Cancelled"
        allowed = tuple(status.value for status in _CANCELLABLE_STATUSES)
        with self._lock:
            self._begin()
            try:
                row = self._conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
                if row is None:
                    raise JobNotFoundError(job_id)
                if row["status"] not in allowed:
                    raise InvalidJobStateError(
                        f"job {job_id} is {row['status']}; only queued/retry/needs_review can be canceled"
                    )
                self._conn.execute(
                    """
                    UPDATE jobs
                    SET status = ?, updated_at = ?, finished_at = ?, last_error = ?
                    WHERE id = ? AND status IN (?, ?, ?)
                    """,
                    (
                        JobStatus.CANCELED.value,
                        now_text,
                        now_text,
                        error,
                        job_id,
                        *allowed,
                    ),
                )
                result = self._conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
                self._record_event(
                    job_id,
                    "cancel",
                    {"reason": reason},
                    created_at=self._now(),
                )
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
        return self._row_to_job(result)

    def requeue(self, job_id: str, *, available_at: datetime | str | None = None) -> Job:
        """Explicitly resume a review item without erasing cumulative attempts."""

        now = self._now()
        available = _as_utc(available_at, default=now)
        now_text = _timestamp(now)
        with self._lock:
            self._begin()
            try:
                row = self._conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
                if row is None:
                    raise JobNotFoundError(job_id)
                if row["status"] != JobStatus.NEEDS_REVIEW.value:
                    raise InvalidJobStateError("only needs_review jobs can be requeued")
                if row["delivery_state"] == DeliveryState.UNKNOWN.value:
                    raise InvalidJobStateError(
                        "delivery is unknown; explicitly review delivery before retry"
                    )
                self._conn.execute(
                    """
                    UPDATE jobs SET status = ?, available_at = ?, updated_at = ?,
                        max_attempts = max_attempts + ?, finished_at = NULL, backoff_seconds = 0,
                        last_error = NULL
                    WHERE id = ? AND status = ?
                    """,
                    (
                        JobStatus.QUEUED.value,
                        _timestamp(available),
                        now_text,
                        MANUAL_RETRY_BUDGET,
                        job_id,
                        JobStatus.NEEDS_REVIEW.value,
                    ),
                )
                result = self._conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
                self._record_event(
                    job_id,
                    "retry",
                    {"manual": True, "attempt": result["attempts"], "max_attempts": result["max_attempts"]},
                    created_at=now,
                )
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
        return self._row_to_job(result)

    def retry_failed(self, job_id: str) -> Job:
        """Explicitly retry a failed job without resetting its attempt history."""

        now = self._now()
        now_text = _timestamp(now)
        with self._lock:
            self._begin()
            try:
                row = self._conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
                if row is None:
                    raise JobNotFoundError(job_id)
                if row["status"] != JobStatus.FAILED.value:
                    raise InvalidJobStateError(f"job {job_id} is {row['status']}, not failed")
                if row["delivery_state"] == DeliveryState.UNKNOWN.value:
                    raise InvalidJobStateError(
                        "delivery is unknown; explicitly review delivery before retry"
                    )
                if classify_retry(row["last_error"] or "") is not RetryDecision.RETRY:
                    raise InvalidJobStateError("job failure is not classified as transient")

                delay = self.retry_policy.delay_for(1)
                self._conn.execute(
                    """
                    UPDATE jobs
                    SET status = ?, max_attempts = max_attempts + ?, available_at = ?, updated_at = ?,
                        finished_at = NULL, backoff_seconds = ?, last_error = NULL,
                        claim_token = NULL, claimed_at = NULL, worker_id = NULL
                    WHERE id = ? AND status = ?
                    """,
                    (
                        JobStatus.RETRY.value,
                        MANUAL_RETRY_BUDGET,
                        _timestamp(now + timedelta(seconds=delay)),
                        now_text,
                        delay,
                        job_id,
                        JobStatus.FAILED.value,
                    ),
                )
                result = self._conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
                self._record_event(
                    job_id,
                    "retry",
                    {"manual": True, "attempt": result["attempts"], "max_attempts": result["max_attempts"]},
                    created_at=now,
                )
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
        return self._row_to_job(result)

    def set_delivery_state(
        self,
        job_id: str,
        state: DeliveryState | str,
        *,
        claim_token: str | None = None,
    ) -> Job:
        try:
            state_value = DeliveryState(state).value
        except ValueError as exc:
            raise ValueError(f"invalid delivery_state: {state}") from exc
        now_text = _timestamp(self._now())
        with self._lock:
            self._begin()
            try:
                row = self._conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
                if row is None:
                    raise JobNotFoundError(job_id)
                if claim_token is not None:
                    self._ensure_running(row, job_id, claim_token)
                self._conn.execute(
                    "UPDATE jobs SET delivery_state = ?, updated_at = ? WHERE id = ?",
                    (state_value, now_text, job_id),
                )
                result = self._conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
                if row["delivery_state"] != state_value:
                    self._record_event(
                        job_id,
                        "delivery",
                        {"from": row["delivery_state"], "to": state_value},
                        created_at=now_text,
                    )
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
        return self._row_to_job(result)

    def review_delivery(
        self,
        job_id: str,
        state: DeliveryState | str = DeliveryState.PENDING,
    ) -> Job:
        """Acknowledge an UNKNOWN delivery before any retry is allowed."""

        try:
            state_value = DeliveryState(state).value
        except ValueError as exc:
            raise ValueError(f"invalid delivery_state: {state}") from exc
        if state_value in {DeliveryState.SENDING.value, DeliveryState.UNKNOWN.value}:
            raise ValueError("delivery review must resolve UNKNOWN to a known state")
        now = self._now()
        now_text = _timestamp(now)
        with self._lock:
            self._begin()
            try:
                row = self._conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
                if row is None:
                    raise JobNotFoundError(job_id)
                if row["delivery_state"] != DeliveryState.UNKNOWN.value:
                    raise InvalidJobStateError("only unknown deliveries require explicit review")
                self._conn.execute(
                    "UPDATE jobs SET delivery_state = ?, updated_at = ? WHERE id = ?",
                    (state_value, now_text, job_id),
                )
                result = self._conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
                self._record_event(
                    job_id,
                    "delivery",
                    {"from": DeliveryState.UNKNOWN.value, "to": state_value, "reviewed": True},
                    created_at=now,
                )
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
        return self._row_to_job(result)

    def recover_interrupted(self) -> int:
        """Move running work to review without incrementing attempts.

        A job that was in-flight during artifact delivery is explicitly
        ``unknown``: Telegram may have accepted the request before the process
        died, so replaying it automatically could duplicate an artifact.
        """

        now = self._now()
        now_text = _timestamp(now)
        with self._lock:
            self._begin()
            try:
                rows = self._conn.execute(
                    "SELECT id, delivery_state FROM jobs WHERE status = ?",
                    (JobStatus.RUNNING.value,),
                ).fetchall()
                result = self._conn.execute(
                    """
                    UPDATE jobs
                    SET status = ?, updated_at = ?, available_at = ?, last_error = ?,
                        delivery_state = CASE
                            WHEN delivery_state = ? THEN ?
                            ELSE delivery_state
                        END,
                        claim_token = NULL, claimed_at = NULL, worker_id = NULL
                    WHERE status = ?
                    """,
                    (
                        JobStatus.NEEDS_REVIEW.value,
                        now_text,
                        now_text,
                        RECOVERY_ERROR,
                        DeliveryState.SENDING.value,
                        DeliveryState.UNKNOWN.value,
                        JobStatus.RUNNING.value,
                    ),
                )
                for row in rows:
                    self._record_event(
                        row["id"],
                        "recover",
                        {"from": JobStatus.RUNNING.value, "to": JobStatus.NEEDS_REVIEW.value},
                        created_at=now,
                    )
                    if row["delivery_state"] == DeliveryState.SENDING.value:
                        self._record_event(
                            row["id"],
                            "delivery",
                            {"from": DeliveryState.SENDING.value, "to": DeliveryState.UNKNOWN.value},
                            created_at=now,
                        )
                self._conn.commit()
                return result.rowcount
            except Exception:
                self._conn.rollback()
                raise

    def _ensure_running(
        self,
        row: sqlite3.Row | None,
        job_id: str,
        claim_token: str | None,
    ) -> None:
        if row is None:
            raise JobNotFoundError(job_id)
        if row["status"] != JobStatus.RUNNING.value:
            raise InvalidJobStateError(f"job {job_id} is {row['status']}, not running")
        if claim_token is not None and row["claim_token"] != claim_token:
            raise InvalidJobStateError(f"claim token does not own job {job_id}")


_CANCELLABLE_STATUSES = {
    JobStatus.QUEUED,
    JobStatus.RETRY,
    JobStatus.NEEDS_REVIEW,
}


def exit_cleanly_on_signals(*signums: int) -> None:
    """Biến SIGTERM/SIGHUP thành SystemExit để các khối finally kịp chạy.

    Mặc định SIGTERM (launchd/kickstart dùng khi dừng dịch vụ) giết tiến trình
    ngay, nên SQLiteResourceLock không được nhả và tiến trình thay thế phải chờ
    hết lease. Chỉ gọi được từ main thread.
    """
    import signal

    def _handler(signum: int, _frame: Any) -> None:
        raise SystemExit(128 + signum)

    for signum in signums or (signal.SIGTERM, signal.SIGHUP):
        signal.signal(signum, _handler)


class SQLiteResourceLock:
    """A lease-based named lock stored in SQLite.

    The lock is safe across processes using the same database.  It should be
    used as a context manager for single-instance services; ``lease_seconds``
    bounds how long a crashed owner can block a replacement process.
    """

    def __init__(
        self,
        db_path: str | Path,
        name: str,
        *,
        lease_seconds: float = 60.0,
        busy_timeout_ms: int = DEFAULT_BUSY_TIMEOUT_MS,
        owner_token: str | None = None,
        clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        if db_path == ":memory:":
            raise ValueError("resource locks require a file-backed SQLite database")
        if not name or not isinstance(name, str):
            raise ValueError("name must be a non-empty string")
        if not math.isfinite(lease_seconds) or lease_seconds <= 0:
            raise ValueError("lease_seconds must be > 0")
        if busy_timeout_ms < 0:
            raise ValueError("busy_timeout_ms must be >= 0")
        self.db_path = str(db_path)
        self.name = name
        self.lease_seconds = float(lease_seconds)
        self._clock = clock
        self.owner_token = owner_token or secrets.token_urlsafe(24)
        self._held = False
        self._closed = False
        self._conn = sqlite3.connect(
            self.db_path,
            timeout=busy_timeout_ms / 1000,
            isolation_level=None,
            check_same_thread=False,
        )
        _configure_connection(self._conn, busy_timeout_ms)
        _migrate(self._conn)

    def _now(self) -> datetime:
        return _as_utc(self._clock())

    def _try_acquire(self) -> bool:
        now = self._now()
        now_text = _timestamp(now)
        expiry_text = _timestamp(now + timedelta(seconds=self.lease_seconds))
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            row = self._conn.execute(
                "SELECT owner_token, expires_at FROM resource_locks WHERE name = ?",
                (self.name,),
            ).fetchone()
            available = row is None or row["owner_token"] == self.owner_token or _as_utc(row["expires_at"]) <= now
            if not available:
                self._conn.rollback()
                return False
            if row is None:
                self._conn.execute(
                    "INSERT INTO resource_locks(name, owner_token, acquired_at, expires_at) VALUES (?, ?, ?, ?)",
                    (self.name, self.owner_token, now_text, expiry_text),
                )
            else:
                self._conn.execute(
                    """
                    UPDATE resource_locks SET owner_token = ?, acquired_at = ?, expires_at = ?
                    WHERE name = ?
                    """,
                    (self.owner_token, now_text, expiry_text, self.name),
                )
            self._conn.commit()
            self._held = True
            return True
        except Exception:
            self._conn.rollback()
            raise

    def acquire(self, *, blocking: bool = False, timeout: float | None = None, poll_interval: float = 0.1) -> bool:
        if self._closed:
            raise LockNotHeldError("lock is closed")
        if poll_interval <= 0:
            raise ValueError("poll_interval must be > 0")
        if self._held:
            return True
        if timeout is not None and timeout < 0:
            raise ValueError("timeout must be >= 0")
        if not blocking:
            return self._try_acquire()

        deadline = time.monotonic() + (timeout if timeout is not None else 30.0)
        while True:
            try:
                if self._try_acquire():
                    return True
            except sqlite3.OperationalError as exc:
                if "locked" not in str(exc).lower() and "busy" not in str(exc).lower():
                    raise
            if time.monotonic() >= deadline:
                return False
            time.sleep(min(poll_interval, max(0.0, deadline - time.monotonic())))

    def require(self, *, timeout: float | None = None) -> SQLiteResourceLock:
        if not self.acquire(blocking=timeout != 0, timeout=timeout):
            raise LockNotAvailableError(f"lock is already held: {self.name}")
        return self

    def refresh(self) -> bool:
        if self._closed or not self._held:
            raise LockNotHeldError(f"lock is not held: {self.name}")
        now = self._now()
        expiry = _timestamp(now + timedelta(seconds=self.lease_seconds))
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            result = self._conn.execute(
                "UPDATE resource_locks SET expires_at = ? WHERE name = ? AND owner_token = ? AND expires_at > ?",
                (expiry, self.name, self.owner_token, _timestamp(now)),
            )
            self._conn.commit()
            self._held = result.rowcount == 1
            return self._held
        except Exception:
            self._conn.rollback()
            raise

    def release(self) -> bool:
        if self._closed or not self._held:
            return False
        if self._conn.in_transaction:
            # Một tín hiệu dừng có thể cắt ngang refresh() giữa transaction.
            self._conn.rollback()
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            result = self._conn.execute(
                "DELETE FROM resource_locks WHERE name = ? AND owner_token = ?",
                (self.name, self.owner_token),
            )
            self._conn.commit()
            self._held = False
            return result.rowcount == 1
        except Exception:
            self._conn.rollback()
            raise

    @property
    def held(self) -> bool:
        return self._held

    def close(self) -> None:
        if self._closed:
            return
        try:
            self.release()
        finally:
            self._conn.close()
            self._closed = True

    def __enter__(self) -> SQLiteResourceLock:
        if not self.acquire():
            raise LockNotAvailableError(f"lock is already held: {self.name}")
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()


class RenewableLockGuard:
    """Keep a held resource lock alive in a small background refresh loop.

    The guard reports a lost lease at the end of the context.  Callers must
    check that boundary before committing success; a job may continue doing
    best-effort cleanup after a lease loss, but it must not be reported done.
    """

    def __init__(
        self,
        lock: SQLiteResourceLock,
        *,
        refresh_interval: float | None = None,
    ) -> None:
        interval = refresh_interval
        if interval is None:
            interval = min(lock.lease_seconds / 3.0, 300.0)
        if not math.isfinite(interval) or interval <= 0 or interval >= lock.lease_seconds:
            raise ValueError("refresh_interval must be positive and shorter than the lease")
        self.lock = lock
        self.refresh_interval = float(interval)
        self._stop = threading.Event()
        self._lost = threading.Event()
        self._thread: threading.Thread | None = None

    def __enter__(self) -> RenewableLockGuard:
        self.lock.require(timeout=0)
        self._thread = threading.Thread(
            target=self._refresh_loop,
            name=f"lock-refresh:{self.lock.name}",
            daemon=True,
        )
        self._thread.start()
        return self

    def _refresh_loop(self) -> None:
        while not self._stop.wait(self.refresh_interval):
            try:
                if not self.lock.refresh():
                    self._lost.set()
                    return
            except Exception:
                self._lost.set()
                return

    def assert_held(self) -> None:
        if self._lost.is_set() or not self.lock.held:
            raise LockNotHeldError(f"renewable lock lease was lost: {self.lock.name}")

    @property
    def lost(self) -> bool:
        return self._lost.is_set() or not self.lock.held

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=max(1.0, min(self.refresh_interval, 5.0)))
        try:
            if exc_type is None:
                self.assert_held()
        finally:
            self.lock.close()


class SingleInstanceLock(SQLiteResourceLock):
    """Named convenience wrapper for the process-level lock."""

    def __init__(self, db_path: str | Path, *, name: str = "ebook-shortform", **kwargs: Any) -> None:
        super().__init__(db_path, name, **kwargs)


ResourceLock = SQLiteResourceLock
JobStore = SQLiteJobStore


def single_instance_lock(
    db_path: str | Path,
    *,
    name: str = "ebook-shortform",
    **kwargs: Any,
) -> SingleInstanceLock:
    """Return a named lock suitable for a daemon's ``with`` block."""

    return SingleInstanceLock(db_path, name=name, **kwargs)


__all__ = [
    "MANUAL_RETRY_BUDGET",
    "SCHEMA_VERSION",
    "DeliveryState",
    "InvalidJobStateError",
    "Job",
    "JobNotFoundError",
    "JobStatus",
    "JobStoreError",
    "JobEvent",
    "JobStore",
    "LockNotAvailableError",
    "LockNotHeldError",
    "ResourceLock",
    "RetryDecision",
    "RetryPolicy",
    "RenewableLockGuard",
    "SQLiteJobStore",
    "SQLiteResourceLock",
    "SingleInstanceLock",
    "calculate_backoff",
    "classify_retry",
    "is_retryable_error",
    "single_instance_lock",
]
