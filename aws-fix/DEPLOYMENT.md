# AWS collector contention fix

Deployed 2026-09-14 at 21:55 UTC to `/home/ubuntu/analyzer` on the AWS server.

Changed `database.py` and `scripts/infer_trades.py`:

- Commit trade-ad ingestion before computing admission and asset aggregates.
- Run both aggregates without a write transaction, then publish cohort changes in one short transaction.
- Start asset aggregation with recent ads, using the existing date and ad-item indexes.
- Retry SQLite BUSY/LOCKED failures up to three attempts per market cycle. Persistent contention in daemon mode defers to the next scheduled cycle; other database errors still surface.
- Flush cycle output for operational verification.

Ad storage and cohort publication are now separate commits. If publication fails, ads remain saved and the next collection recomputes the cohort.

Validation: 44 tests passed, including three new regression tests. One existing evaluator test fails because its mock does not accept the current `recency_half_life_days` argument; confirmed the same failure on original deployed code.

Original production files are backed up at `/home/ubuntu/analyzer/backups/lock-fix-20260914/`. The two affected services are `roblox-market` and `rolimons-trade-ads`.

This directory is an isolated copy of server source; the original local project was not replaced. `prepare_fix.py` is a one-time transformation for the original source and must not be rerun on patched files.

Polling budgets and intervals were not changed. Backlog capacity still needs separate tuning after stability is established.

Live verification through 22:00:27 UTC: both affected services active with zero restarts. The market cycle completed at 21:57:54 UTC, polling five users, processing owner sweeps, and creating 37 inferred trades (IDs 2409–2445). Trade-ad ingestion continued concurrently. No database-lock errors appeared in the inspected post-deployment market log.
