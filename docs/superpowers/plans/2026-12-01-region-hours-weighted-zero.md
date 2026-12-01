# Plan: `--region-hours` skips weighted-0 hours

Spec: `docs/superpowers/specs/2026-12-01-region-hours-weighted-zero-design.md`.
Branch `fix/region-hours-weighted-zero` from `main` (05eadc37), its own PR into `main`.

1. Oracle test in `test_repair.py` comparing `missing_region_hours` (with `skipped`) against
   `compute_region_summary` over the rule fixtures, both monitor-filter modes; fill then
   re-scan; command output test. Update the query-count and SQL-shape assertions.
2. `repair.py`: `_monitor_hours` (raw SQL best-summary query), grades in one query, the
   week's score-0 `HealthCheck` rows, per-monitor weights computed once, `skipped` keyword.
3. `repair_summaries`: pass `skipped`, print `region hour skipped: ...`.
4. `CLAUDE.md`: replace the `repair_summaries` limit about weighted-0 hours.
5. Measure old vs new on the local dev DB (throwaway container, worktree mounted, tract,
   dry run, away from :40-:50), and spot-check a sample against `compute_region_summary`.
6. Summaries suite; PR into `main`; tell the coordinator the measurements and the PR.

Test command (worktree, `.env.test` copied in):

    podman run --rm --network sjvaircom_sjvair-net --env-file .env.test -e BAM_MIRROR_ENABLED=0 -e TWILIO_AUTH_TOKEN=test-token -v "$PWD":/app:z -w /app sjvair-com-test:restamp pytest camp/apps/summaries -q -n 4 --dist loadscope
