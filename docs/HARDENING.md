# Hardening notes

## Processing lock

Long-running bot jobs hold the `ebook-processing` SQLite lease through a
renewable guard. The lease is deliberately long and refreshed well before
expiry. A lost refresh makes the worker fail the job path; it cannot commit a
successful job after losing the lease.

This is parent-process coordination only. It does **not** claim to supervise
renderer/ffmpeg children after the Python parent dies. Such children may
continue writing output after a crash. Recovery therefore moves interrupted
jobs to `needs_review`, and the next owner must pass the single-instance
recovery gate before processing more work. Operators should use the long lease
and drain/idle procedure in the deployment checklist to reduce this window,
not to treat it as child-process supervision.

## Delivery state

Artifact uploads persist `sending` before the network request, `delivered` only
after Telegram confirms success, and `unknown` on timeout/request failure.
Progress messages are not artifacts and do not change this state. A crash
during `sending` recovers as `needs_review` + `unknown`; automatic retry and
`/retry` remain blocked until an operator explicitly reviews the delivery.

## Cast/render restart limitation

Cast jobs persist their transcript turns in `processing/` and their metadata
in `.pending_casts.json`, while the durable queue stores a `cast_token`. This
is enough for normal restart recovery while both files remain intact, but the
token remains a dependency: if either state file is missing or corrupt, the
render job cannot reconstruct the cast and must be reviewed/requeued manually.
The implementation does not claim that a token-only job is self-contained.

## Candidate-to-live deployment checklist

1. Keep the live bot running from the original tree while validating this candidate worktree.
2. Verify the original dirty baseline still matches `/tmp/ebook-shortform-user-baseline.patch` and `/tmp/ebook-shortform-user-baseline.status`.
3. Wait until `/jobs` or the current logs show no running render, cast, upload, or scheduled pipeline process.
4. Stop the Telegram LaunchAgent only inside the approved deployment window; do not reload while a job is active.
5. Apply the hardening commit to the live branch and resolve the existing `telegram_inbound_bot.py` changes by preserving both the `chat_id` fix and the durable queue integration.
6. Run the offline unit suite, `py_compile`, and `bash -n auto-pipeline.sh` from the live tree.
7. Back up `config/`, `.pending_casts.json`, `.sent_files.json`, and any existing offset/state files before first start. The new SQLite database is created on first start.
8. Start one bot instance, confirm the single-instance lock is held, and verify `/jobs` plus `/job <id>` from an authorized Telegram account.
9. Submit one small canary job. Confirm enqueue, claim, output delivery, `delivered` state, completion, and a matching event trail before accepting normal traffic.
10. Roll back by stopping the bot, restoring the pre-deployment commit and state backup, then starting one instance. Never delete the SQLite DB during rollback; retain it for audit/recovery.
