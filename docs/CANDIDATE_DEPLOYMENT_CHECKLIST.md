# Candidate-tree deployment checklist

Use a separate candidate worktree for review and cutover. Do not modify the
live checkout from this checklist.

- [ ] Record the original dirty diff before any sync or cutover:
      `git diff > /tmp/ebook-shortform-original-dirty.patch` and save
      `git status --short`.
- [ ] Keep the original dirty patch outside the candidate tree; do not reset,
      clean, overwrite, or force-checkout the live repository.
- [ ] Run the candidate test suite, `py_compile`, and `bash -n`; review the
      resulting diff and migration SQL.
- [ ] Confirm the live bot and processing pipeline are **drained and idle**:
      no running job, no active renderer child, and no pending cutover upload.
- [ ] Acquire the candidate single-instance/processing gates only after the
      drain check; never run candidate and live workers concurrently against
      the same job database.
- [ ] Cut over by an explicit, reversible deployment action approved by the
      operator. Do not restart services as part of validation.
- [ ] After cutover, verify queue/recovery state and delivery audit events
      before allowing new jobs.
- [ ] Preserve the original dirty patch and candidate diff for rollback and
      review; reconcile them manually rather than discarding either diff.
