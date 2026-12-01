# `repair_summaries --region-hours`: skip weighted-0 hours

## Problem

`missing_region_hours` listed a region hour as missing whenever a monitor inside the region
had an hourly `MonitorSummary` row and the region had no hourly `RegionSummary` row. The
region computation (`compute_region_summary`) returns `None`, and so writes no row on purpose,
when no monitor contributes: every monitor with a reading is a low-cost sensor whose health
check scored 0 that hour. Tracts often hold one or two monitors, so this happens every day.
On production about 90% of the tract hours listed since July 2025 are of this kind, and the
fill recomputed each one (about 10 ms an hour) to write nothing.

## Decision

`missing_region_hours` lists an hour only when `compute_region_summary` would write a row
for it. Its rules, mirrored:

- membership is `region.monitors` (the boundary holds the monitor's position);
- per region entry type, a monitor's best hourly summary is the first calibrated processor
  alphabetically, else the raw one. There is no fallback to raw when that summary's `count`
  is 0; such a monitor doesn't contribute for that type;
- the weight is `get_monitor_weight(grade, score)`: FEM/FRM always weighted, LCS weighted
  unless that hour's `HealthCheck` scored 0, no `HealthCheck` row counts as healthy;
- the weight depends on the monitor and the hour, not the entry type. So a region writes a
  row when some member monitor has, for some type, a best summary with `count > 0` and a
  weight above 0.

"Missing" still means the region has no hourly row of any type that hour (the rule before
this change). A region hour that has some types but lacks another stays out of scope.

## Interface

- `missing_region_hours(region_ids, start, end, progress=_noop, skipped=None)`: signature
  and `{region_pk: [hours]}` return shape unchanged (data-dashboard's `post_deploy.py` calls
  it directly). Pass a dict as `skipped` to receive the weighted-0 hours in the same shape.
- The command's lines `region hour scan: week n/N (m missing)` and `region hour: N missing
  hours in M regions[, R rows written]` keep their format; the counts now cover only the
  hours the fill writes. A new line follows: `region hour skipped: K weighted-0 hours in J
  regions`.
- Flags unchanged. `fill_region_hours` and `backfill_region_hours` unchanged.

## Queries

Per run: the regions, one membership query per region (as before), and one `with_grade()`
query for every in-scope monitor. Per week, three bounded queries:

1. Hourly monitor rows (raw SQL): `DISTINCT ON (timestamp, monitor_id, entry_type)` ordered
   calibrated-first then by processor, grouped to `(timestamp, monitor_id, bool_or(count > 0))`.
   Filtered by `monitor_id = ANY(...)` when the scope has at most
   `REGION_HOUR_MONITOR_FILTER_MAX` monitors, as before.
2. Hourly region rows (unchanged).
3. `HealthCheck` rows with `score = 0` in the week, for the in-scope monitors a score of 0
   zeroes (LCS), through the `(monitor, hour)` index. Skipped when there are none.

## Measurements (local dev DB, tract, 3 weeks of Nov 2026, warm)

| Week | Old: s, listed | New: s, missing + skipped | HealthCheck query |
| --- | --- | --- | --- |
| 2026-11-08 | 0.9, 3,174 | 1.0, 509 + 2,665 | 0.01 s |
| 2026-11-15 | 1.0, 7,186 | 1.1, 980 + 6,206 | 0.02 s |
| 2026-11-22 | 1.0, 4,746 | 1.0, 882 + 3,864 | 0.01 s |

Missing plus skipped equals the old count every week. A sample of 300 missing and 300 skipped
hours from 2026-11-15 all agree with `compute_region_summary`. A first version fetched grades
with `region.monitors.with_grade()` per region and ran 0.8 s a week slower; one grade query
for the scope fixed it.

## Tests

`MissingRegionHoursWeightTests` (`test_repair.py`) builds hours covering each rule (all
weighted 0, one FEM among failing LCS, no `HealthCheck`, calibrated count 0 with raw count
above 0, first calibrated processor wins, mixed entry types, score above 0, a region row
already there) and checks the scan, with and without the monitor filter, against
`compute_region_summary` hour by hour; then fills and re-scans to nothing. A command test
checks the three output lines.

## Production

No deploy step. Only the hand-run `repair_summaries --region-hours` changes.
