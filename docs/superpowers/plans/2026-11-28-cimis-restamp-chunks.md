# CIMIS Restamp in Short Chunks Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** `restamp_cimis` re-stamps a station's full history in short, independent, re-runnable chunks with a retrying CIMIS client, and `rebuild_summaries` stops loading a station's whole history into memory.

**Architecture:** A planner yields chunks whose edges fall only where legacy and new stamps agree (the first stored date, or a month 1st whose 00:00 Pacific is PDT). Each chunk is one CIMIS request and one short transaction (raw delete of the window, bulk upsert, `LatestEntry` rebuild when needed), then a pause. Record validation is one generator shared with `handle_payload`.

**Tech Stack:** Django 5.2, PostgreSQL/PostGIS 17, requests, pytest with `django.test.TestCase`.

**Spec:** `docs/superpowers/specs/2026-11-28-cimis-restamp-chunks-design.md`

## Global Constraints

- Branch `fix/cimis-restamp-chunks` from `origin/main` (05eadc37), worktree `sjvair.com/.worktrees/restamp-measure`; the PR goes into `main`.
- Test command (typed in full, never through a shell variable). It runs against the private PostGIS container `restamp-measure-db`, never the shared database:
  `podman run --rm --network restamp-measure-net --env-file .env.test -e DATABASE_URL=postgres://sjvair:measure@restamp-measure-db:5432/sjvair -e BAM_MIRROR_ENABLED=0 -e TWILIO_AUTH_TOKEN=test-token -v /home/alex/workspace/sjvair/sjvair.com/.worktrees/restamp-measure:/app:z -w /app sjvair-com-test:restamp pytest <path> -q -p no:cacheprovider`
- Full suite: the same command with `pytest -n 4 --dist loadscope -q -p no:cacheprovider`.
- Never `git stash`. Never commit `camp/settings/measure.py` (a bind-mount placeholder) or `.env.test`.
- No Claude or AI attribution anywhere: no `Co-Authored-By`, no `Claude-Session`, no "Generated with" lines.
- Tests use `django.test.TestCase` and plain `assert`.
- CIMIS limit: at most 5,020 station-hours per request; `MAX_CHUNK_DAYS = 209`.
- New stamps: `CIMIS.parse_timestamp` (start of hour, fixed PST `CIMIS_TZ`). Old stamps: `CIMIS.legacy_timestamp`. Both unchanged.
- Retries: 4, backoff `(10, 30, 90, 270)` seconds, on `requests.ConnectionError`, `requests.Timeout`, HTTP 429 and HTTP >= 500. Timeout `(10, 120)`. Live tasks: timeout, no retries.
- `--pause` default 5 seconds. Quiet windows before writing a chunk that holds yesterday or today: local minute 40–49, and UTC 12:00–12:09.
- Never print the CIMIS key.

## Review Focus

1. A run crossing Pacific midnight between planning, fetching and writing the last chunk: no hour lost, and the new day is restamped too. Pinned in Task 4 (`test_today_moving_during_the_last_chunk_replans_it`).
2. A station whose history starts mid-winter (like Tulare COS, 2025-11-20): the first chunk runs from that date to the following March 31 (9 chunks through 2026-11-28). Pinned in Task 2 (`test_first_chunk_starting_in_winter_runs_to_march_31`).
3. CIMIS answering with another station's records or a label twice: other stations are ignored, and the last record for a label wins. Pinned in Task 4 (`test_other_stations_and_repeated_labels_in_an_answer`).
4. 2026-11-01, a chunk start that is also the fall-back day, plus a spring-forward day whose 0200 and 0300 shared one legacy stamp: every label gets its own new stamp. Pinned in Task 3 (`test_fall_back_boundary_and_spring_forward_collision`).
5. Retries exhausted partway through a station: earlier chunks stay committed, the station is reported as failed, and a re-run ends with the same rows as an uninterrupted run. Pinned in Task 4 (`test_api_failure_midway_then_rerun_matches_one_pass`).

---

### Task 1: CIMIS client timeout and opt-in retries

**Files:**
- Modify: `camp/apps/monitors/cimis/api.py`
- Test: `camp/apps/monitors/cimis/tests.py` (class `CIMISAPITests`)

**Interfaces:**
- Produces:
  - `class CIMISError(Exception)`.
  - `CIMISAPI(app_key=None, retries=0, sleep=time.sleep)`, with module constants `TIMEOUT = (10, 120)` and `BACKOFF = (10, 30, 90, 270)`.
  - `get_stations()` and `get_hourly_data(...)` unchanged in signature. Both go through `self._get(path, params=None) -> dict`, which passes `timeout=TIMEOUT` and retries as described.

- [ ] **Step 1: Write the failing tests** (patch `requests.Session.get`; pass `sleep=MagicMock()`):
  - `test_requests_pass_the_timeout`: `call.kwargs['timeout'] == (10, 120)`.
  - `test_retries_connection_errors_timeouts_429_and_5xx_with_backoff`: with `retries=4`, side effects `[ConnectionError, Timeout, resp(429), resp(503), resp(200)]` return the data, and the sleeps are `[10, 30, 90, 270]`.
  - `test_gives_up_after_the_retries`: with `retries=4`, five 503s raise `CIMISError` naming 503, after 5 calls.
  - `test_other_4xx_is_not_retried_and_carries_cimis_text`: a 400 with body `{"error":"[ERR2112-DATA VOLUME VIOLATION] ..."}` raises `CIMISError` whose message contains `ERR2112`, after 1 call.
  - `test_default_client_does_not_retry`: `CIMISAPI(app_key='k')` with one 503 raises after 1 call, with no sleep.
  - `test_error_text_never_contains_the_key`: the key is absent from `str(error)`.
- [ ] **Step 2: Run them and see them fail:** the test command with `camp/apps/monitors/cimis/tests.py::CIMISAPITests`. Expect a failure on the missing `CIMISError` or `retries`.
- [ ] **Step 3: Implement it in `api.py`.** Log each retry with `logger.warning` (the attempt, the wait, the reason). For a non-retryable 4xx, take the error text from the JSON `error` (or `Message`) key, falling back to `response.text[:500]`.
- [ ] **Step 4: Run `camp/apps/monitors/cimis/` and see it pass.**
- [ ] **Step 5: Commit** `fix(cimis): CIMIS requests time out, and retry with backoff when asked`.

### Task 2: Chunk planner

**Files:**
- Modify: `camp/apps/monitors/cimis/restamp.py`
- Test: `camp/apps/monitors/cimis/test_restamp.py` (new class `ChunkPlanTests`)

**Interfaces:**
- Produces:
  - `MAX_CHUNK_DAYS = 209`
  - `is_boundary(day: date) -> bool`: `day.day == 1` and 00:00 Pacific on `day` has UTC offset −7 h.
  - `chunk_end(start: date, today: date) -> date`: the day before the first boundary after `start`, capped at `today`. Asserts `(end - start).days + 1 <= MAX_CHUNK_DAYS`.
  - `plan_chunks(start: date, today: date) -> list[tuple[date, date]]`: consecutive `(start, chunk_end)` pairs through `today`.

- [ ] **Step 1: Write the failing tests:**
  - `test_boundaries_are_pdt_month_firsts`: April through November 1sts are boundaries for 2022–2026. December through March 1sts are not, and neither is a mid-month day.
  - `test_each_winter_is_one_chunk`: `plan_chunks(date(2022,1,1), date(2026,11,28))` contains `(date(2022,11,1), date(2023,3,31))` and `(date(2023,11,1), date(2024,3,31))` (leap year, 152 days).
  - `test_first_chunk_starting_in_winter_runs_to_march_31`: `plan_chunks(date(2025,11,20), date(2026,11,28))[0] == (date(2025,11,20), date(2026,3,31))`, and its last chunk is `(date(2026,11,1), date(2026,11,28))`.
  - `test_chunks_cover_every_date_once`: consecutive chunks join with no gap or overlap, from the first date to `today`, and none is over 209 days. Run it for starts 2022-01-01 and 2025-12-18.
  - `test_plan_through_2022_has_the_expected_count`: 2022-01-01 → 2026-11-28 gives 41 chunks (checked by hand: the Jan–Mar 2022 head, 4 winters, 4 × 7 summer months 2022–2025, April–October 2026, the November 2026 tail); the longest is 152 days.
- [ ] **Step 2: Run them and see them fail.**
- [ ] **Step 3: Implement.** Use `settings.DEFAULT_TIMEZONE` and a calendar `datetime.combine` for the offset check, never `timedelta` days on an aware datetime.
- [ ] **Step 4: Run them and see them pass.**
- [ ] **Step 5: Commit** `feat(cimis): plan restamp chunks on dates where old and new stamps agree`.

### Task 3: Shared record rules and the chunk writer

**Files:**
- Modify: `camp/apps/monitors/cimis/models.py` (`readings`, `handle_payload`)
- Modify: `camp/apps/monitors/cimis/restamp.py`
- Test: `camp/apps/monitors/cimis/tests.py` (`handle_payload` tests, unchanged and passing), `camp/apps/monitors/cimis/test_restamp.py` (new class `WriteChunkTests`)

**Interfaces:**
- Consumes: `plan_chunks`, `delete_window`, `rebuild_latest_entries` (existing).
- Produces:
  - `CIMIS.readings(record) -> Iterator[tuple[type[BaseEntry], datetime, str]]`: a lazy generator with exactly `handle_payload`'s filters. `handle_payload` becomes `[e for EM, ts, v in self.readings(record) if (e := self.create_entry(EM, timestamp=ts, value=v))]`, with unchanged behavior, including the partial save before an error.
  - `@dataclass ChunkResult(start: date, end: date, labels: int, deleted: int, written: int, skipped: int, deleted_by_type: dict, fetch_seconds: float = 0.0, write_seconds: float = 0.0)`
  - `class TodayMoved(Exception)`
  - `build_rows(monitor, records) -> tuple[dict[type, dict[datetime, BaseEntry]], int]`: entries from `initialize_entry`, keyed by type and UTC timestamp, with the last one winning. It keeps the readings a malformed record yields before raising (`KeyError, ValueError, TypeError, AttributeError`), counts the record as skipped and calls `sentry_sdk.capture_exception()`.
  - `count_window(monitor, start, end) -> dict[str, int]`: rows in `delete_window` per entry type.
  - `write_chunk(monitor, start, end, records, today_is=None) -> ChunkResult`, in one `transaction.atomic()`:
    1. When `today_is` is given, re-read `today()`. If it is later than `today_is`, raise `TodayMoved`, which rolls the transaction back.
    2. Per entry model: `filter(origin__in=<window qs>).update(origin=None)`, then `<window qs>._raw_delete(<window qs>.db)` (comment why: Django's collector loads every row).
    3. `bulk_create(rows, batch_size=1000, update_conflicts=True, unique_fields=['monitor', 'timestamp', 'sensor', 'stage', 'processor'], update_fields=['value', 'modified'])`.
    4. `rebuild_latest_entries(monitor)` when a `LatestEntry` row for this monitor and the CIMIS entry types has `timestamp` inside the window.

- [ ] **Step 1: Write the failing tests:**
  - `test_rows_match_handle_payload`: build one set of records for 2 dates. They include `Qc == 'N'`, a value of 8460 vapor pressure (doesn't fit), an empty value, a missing item, a 2400 hour, and a record whose `HlyRelHum` is a string (`AttributeError` after `HlyAirTmp` succeeded). Run them through `handle_payload` on station A and through `write_chunk` on station B. For every entry model, the `(timestamp, value, position, location, sensor, stage, processor)` sets are equal, and the skipped count is 1.
  - `test_write_chunk_replaces_legacy_rows`: store legacy rows (`store_legacy`) for 2025-07-15..16, then `write_chunk` with the fake records: the new stamps only, no legacy stamps left.
  - `test_rewriting_a_chunk_is_a_no_op`: run `write_chunk` twice; same rows, same count.
  - `test_fall_back_boundary_and_spring_forward_collision`: chunk `(2026,11,1)..(2026,11,3)` over legacy rows writes 72 distinct stamps per type. Chunk `(2025,3,8)..(2025,3,10)` writes 72 distinct stamps per type, including both `(2025-03-09, 0200)` and `(0300)`.
  - `test_live_row_inside_the_window_is_updated_not_an_error`: patch `_raw_delete` to delete, then insert a committed new-style row for one label with another value. `write_chunk` ends with the API's value and raises nothing.
  - `test_latest_entry_rebuilt_only_when_the_window_holds_it`: a chunk holding the newest rows gives `LatestEntry` rows pointing at existing entries with the newest timestamps. An earlier chunk leaves `LatestEntry` untouched (same `entry_id`s).
  - `test_today_moved_rolls_back`: with `today_is=date(2026,11,28)` and `today` patched to 2026-11-29, `TodayMoved` is raised and the rows are unchanged.
  - `test_a_derived_entry_pointing_into_the_window_keeps_existing`: an entry with `origin` set to a windowed row survives with `origin=None`.
- [ ] **Step 2: Run them and see them fail.**
- [ ] **Step 3: Implement `readings`, then the restamp functions.**
- [ ] **Step 4: Run `camp/apps/monitors/cimis/` and see it pass** (the existing `handle_payload` tests included).
- [ ] **Step 5: Commit** `feat(cimis): write a restamp chunk in one short bulk transaction`.

### Task 4: Station loop

**Files:**
- Modify: `camp/apps/monitors/cimis/restamp.py` (`restamp_station`, `fetch_records`, `wait_for_quiet`, `RestampResult`)
- Test: `camp/apps/monitors/cimis/test_restamp.py` (existing `RestampStationTests`, adapted; new tests)

**Interfaces:**
- Consumes: Tasks 1–3.
- Produces:
  - `fetch_records(monitor, start, end, api) -> list[dict]`: one `get_hourly_data(start_date=start, end_date=end)`, keeping only `record['Station'] == monitor.station_number`.
  - `in_quiet_window(now: datetime) -> bool` (local minute 40–49, or UTC hour 12 and minute 0–9). `wait_for_quiet(sleep, on_wait)` loops on it with 30 s sleeps.
  - `RestampResult` gains `chunks: list[ChunkResult]` and `stopped: bool = False`; its totals add up the chunks.
  - `restamp_station(monitor, dry_run, api=None, pause=5.0, on_chunk=None, should_stop=lambda: False, sleep=time.sleep) -> RestampResult`. The default `api` is `CIMISAPI(retries=4)`. For each next chunk from `chunk_end(start, today())`: fetch, then `check_answer(monitor, start, end, records)`. The dry run calls `count_window`; the real run waits for quiet when `end >= today() - 1 day`, then calls `write_chunk(..., today_is=end if end == today() else None)` (on `TodayMoved`, re-plan from the same start). Then `on_chunk(result)`. If `should_stop()`, return with `stopped=True`. Otherwise `sleep(pause)` unless the chunk was the last. `ShortAnswer` and `CIMISError` propagate, with earlier chunks committed.

- [ ] **Step 1: Adapt `fake_api` to ranges** (records for every date in `[start_date, end_date]`, raising when `error_on` falls in the range). Write the failing tests:
  - `test_one_request_per_chunk`: a station stored 2025-01-01..2025-08-15 with today 2025-08-15 makes exactly 6 requests, in order: `(01-01, 03-31)`, `(04-01, 04-30)`, `(05-01, 05-31)`, `(06-01, 06-30)`, `(07-01, 07-31)`, `(08-01, 08-15)`.
  - `test_matches_a_single_pass` (the order and re-run proof): `restamp_station` over 2025-02-20..2025-07-10 gives exactly `{parse_timestamp(r): value}` for every fake record. The same holds after running the chunks in reverse with `write_chunk`, and after running the whole station a second time.
  - `test_stop_after_a_chunk_then_rerun_matches_one_pass`: with `should_stop` true after the 2nd chunk, `stopped is True` and 2 chunks are written. A re-run gives the single-pass rows.
  - `test_api_failure_midway_then_rerun_matches_one_pass`: a `CIMISError` in chunk 3 propagates, and chunks 1–2 are restamped. A re-run without the error gives the single-pass rows.
  - `test_short_answer_stops_before_that_chunk`: a stored date with no labels in chunk 2 raises `ShortAnswer`. Chunk 1 is restamped, and chunk 2 still holds legacy rows.
  - `test_today_moving_during_the_last_chunk_replans_it`: `today` returns 2025-12-01 during planning and 2025-12-02 once inside the write. The station ends restamped through 2025-12-02, including its 0100 hour.
  - `test_other_stations_and_repeated_labels_in_an_answer`: extra station-`9` records are ignored. A label sent twice keeps the second value.
  - `test_waits_outside_quiet_windows_for_the_live_chunk`: with `timezone.now` patched to 19:42 local, then 19:50, there's one 30 s wait before the last chunk and none before earlier chunks.
  - `test_pause_between_chunks_not_after_the_last`: with `pause=5`, `sleep` gets `n_chunks - 1` calls of 5.
  - `test_dry_run_fetches_checks_and_writes_nothing`: per-chunk counts equal the legacy rows, and nothing changes.
  - Keep the existing tests (adjusting only the 1-request-per-date assumption): first PST hour kept, runs through today, today is Pacific, malformed record skipped, nothing stored, other stations untouched, a short answer for a stored date.
- [ ] **Step 2: Run them and see them fail.**
- [ ] **Step 3: Implement it. Update `restamp.py`'s module and `restamp_station` docstrings** for chunks, boundaries and re-reading today.
- [ ] **Step 4: Run `camp/apps/monitors/cimis/` and see it pass.**
- [ ] **Step 5: Commit** `feat(cimis): restamp a station chunk by chunk, re-runnable after any stop`.

### Task 5: Command, signals and docs

**Files:**
- Modify: `camp/apps/monitors/cimis/management/commands/restamp_cimis.py`, `CLAUDE.md` (the restamp paragraph under "CIMIS Weather Summaries")
- Test: `camp/apps/monitors/cimis/test_restamp.py` (command tests)

**Interfaces:**
- Consumes: `restamp_station(..., pause, on_chunk, should_stop)`.
- Produces: the command options `--monitor` (unchanged), `--dry-run` (unchanged) and `--pause SECONDS` (float, default 5.0, also between stations). Output:
  - Per station: the first stored date, `chunks planned: N`.
  - One line per chunk: `  {start}..{end}: labels {n}, in window {d}, written {w}, skipped {s}, fetch {f:.1f}s, write {t:.1f}s`. In a dry run, `written` is replaced by `(dry run)`.
  - The existing totals lines, kept as they are (`labels fetched:`, `rows in the window:` per type, `rows in the window, total:`, `rows written:`, `malformed records skipped:`), plus `time: {s:.0f}s`.
  - Failures: `CommandError('Failed for: ...')` as now, plus per station `  failed after {k} finished chunk(s): {error}`.
  - A stop: `CommandError('Stopped after {station} chunk {start}..{end}; run the same command again to finish.')`.

- [ ] **Step 1: Write the failing tests:**
  - `test_command_prints_each_chunk_and_totals` (asserts a chunk line and the kept totals lines).
  - `test_command_pause_option_is_used` (patch `time.sleep` in `restamp`).
  - `test_command_stops_cleanly_on_signal`: call the installed SIGTERM handler from inside `on_chunk` after chunk 1. The command raises a `CommandError` containing `run the same command again`, and chunk 2 is not written.
  - `test_command_survives_a_closed_stdout`: an stdout whose `write` raises `BrokenPipeError` after the first line still commits every chunk.
  - Keep the existing command tests (requires `--monitor`, no `--end`, short answer reported, unknown monitor, dry run writes nothing).
- [ ] **Step 2: Run them and see them fail.**
- [ ] **Step 3: Implement.** In `handle`, install handlers for SIGINT, SIGTERM and SIGHUP that set a flag, and restore the old handlers in `finally`. Wrap writes in a helper that swallows `BrokenPipeError`/`OSError`. Update the `help` text. Rewrite CLAUDE.md's restamp paragraph: chunks and their boundaries, one request per chunk, short transactions, `--pause`, a stop finishes the current chunk, resume by re-running, a failed station keeps its finished chunks, the dry run fetches (about 45 requests per full-history station), the live tasks have a timeout.
- [ ] **Step 4: Run `camp/apps/monitors/cimis/` and see it pass.**
- [ ] **Step 5: Commit** `feat(cimis): restamp_cimis pauses, reports each chunk and stops cleanly`.

### Task 6: `rebuild_summaries` hourly backfill a month at a time

**Files:**
- Modify: `camp/apps/summaries/management/commands/rebuild_summaries.py` (`_backfill_monitor_summaries`)
- Test: `camp/apps/summaries/tests.py` (a rebuild test class; find the existing `rebuild_summaries` tests there and add beside them)

**Interfaces:**
- Consumes: `iter_period_starts`, `period_end` from `camp.apps.summaries.periods`.
- Produces: `_backfill_monitor_summaries(monitors, start, end)` calls `backfill_monitor_hours(monitor, max(ws, start), min(period_end('month', ws), end), models)` for each `ws` in `iter_period_starts('month', start, end)`.

- [ ] **Step 1: Write the failing tests:**
  - `test_sync_rebuild_backfills_hours_one_month_at_a_time`: a patched `backfill_monitor_hours` records its windows for a range from 2026-02-15 to 2026-04-10. The windows are `[02-15, 03-01)`, `[03-01, 04-01)` and `[04-01, 04-10)` in Pacific, joined with no gaps.
  - `test_monthly_backfill_writes_the_same_hours_as_one_call`: hourly PM2.5 entries over 2026-03-07 → 2026-03-10 (the spring-forward day) and across a month start. `MonitorSummary` HOURLY rows from the command equal those from one `backfill_monitor_hours` call over the whole range (compare `(timestamp, entry_type, processor, count, mean, is_complete)`).
- [ ] **Step 2: Run them and see them fail.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run `camp/apps/summaries/` and see it pass.**
- [ ] **Step 5: Commit** `perf(summaries): rebuild_summaries holds one month of hours at a time`.

### Task 7: Measure the built code and record it

Not TDD: this is the measurement the spec requires. Use the probe scripts in the session scratchpad's `probe/` (`run.sh`, `site_probe.sh`, `live_writer.py`, `xact_sampler.sh`, `measure_rebuild.py`), adapted to the new interface. Start every timed run outside :40–:49.

- [ ] **Step 1: Reset the private DB from the seed:** `podman exec restamp-measure-db dropdb -U sjvair sjvair && podman exec restamp-measure-db createdb -U sjvair -T sjvair_seed sjvair`, then restart `restamp-measure-web`.
- [ ] **Step 2: Dry run against the real CIMIS API** for station 80 (`restamp_cimis --monitor=<pk> --dry-run`). Record the requests, the wall time, peak RSS, and any retries.
- [ ] **Step 3: Real run against the real API** with every probe on: record the LSN before and after, the oldest transaction every 5 s, reads every 10 s, the live writer every 20 s (with a record that has values), and peak RSS. Record the wall time, the longest transaction, WAL, the lock waits seen by the live writer, and read medians and maxima against the idle baseline.
- [ ] **Step 4: Check the result against today's code:** per entry type, the station's `(timestamp, value)` set equals the one left by today's code in the earlier run. Rebuild that from the seed into a second database with `createdb -T`, or compare against `parse_timestamp` of the saved records.
- [ ] **Step 5: Re-run the finished station.** Record that its rows are identical and its time.
- [ ] **Step 6: Run `rebuild_summaries`** for station 80 with the probes. Record peak RSS (target: well under 1 GB), the time and WAL.
- [ ] **Step 7: Fill in the spec:** the measured table for the new code, the chosen `--pause` default (with its reason), what the website should feel like, and the production estimate. The estimate gives the total, per station (21 full-history stations and 2 short ones) and dry run, and how to split the run across sessions. Commit as `docs(spec): measured chunked restamp and rebuild`.

### Task 8: Full suite and PR

- [ ] **Step 1: Run the full suite** (the command in Global Constraints), teeing the output to a log in the scratchpad. Everything passes.
- [ ] **Step 2: Push the branch** and open a PR into `main` with `gh pr create --base main`. The description covers what changed, the measurements, the interface changes, and **"Production needs a deploy step: after deploying, run `restamp_cimis` per station, then `rebuild_summaries` per station (unchanged order)."** No to-do lists for other projects, and no attribution lines.
- [ ] **Step 3: Check CI with `gh pr checks <n>`.** Don't merge: merging needs the user's yes in this session.
- [ ] **Step 4: Tell the coordinator** (`data-dashboard-bb`) the PR, the interface changes, and the measurements.
