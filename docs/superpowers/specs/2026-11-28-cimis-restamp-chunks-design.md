# CIMIS restamp in short chunks — Design

## Summary

Make `restamp_cimis` safe to run on production's full CIMIS history. Each station
is re-stamped one date chunk at a time: one CIMIS request per chunk, then one short
transaction that bulk-deletes the chunk's rows and bulk-writes their new stamps,
then a pause. Chunk boundaries are placed only where the old and the new stamps
agree, so chunks are independent: any chunk can be re-run, in any order, and a
stopped or dropped run is resumed by running the command again.

## Why

`restamp_cimis` (ba8e7374, 3e22e8e9, 7f892ec1) was tested only locally, where a
station holds about 33 days. On production, 21 of 23 stations hold readings from
2022-01-01 (about 1,790 days); #270 Tulare COS starts 2025-11-20 and #269 Los
Banos II 2025-12-18. The user wants the re-stamp to finish, survive API errors,
and "not flood the server or database with so much work, that the website is
unusable". Safety comes before speed: a run of many hours is fine. The run happens
through a `heroku run` one-off dyno (Standard-2X, 1 GB) whose connection may drop.

## Measurements (today's code, step 1)

Local, 2026-11-28. Real CIMIS #80 (Fresno State) history, 2022-01-01 to
2026-11-28, fetched once and served by a fake API, so the database cost is
measured alone. A private PostGIS 17 container was seeded with it under the
legacy stamps and cloned to 22 more stations: 10.9M rows in the 12 CIMIS entry
tables, 473,106 of them station 80's. The local machine is faster than
production's database (CrunchyData, 8 vCores, 32 GB), so these are lower bounds.

| | today's code |
|---|---|
| API calls for one station | 1,793 (one per date); ~15 min against the real API |
| Dry run | 36 queries, ~1 s of database; peak RSS 566 MB |
| Real run, wall time | 4,525 s (75 min), all in one transaction |
| Queries | 3,317,038 (~7 per value: SELECT 1.42M; INSERT, UPDATE, SAVEPOINT, RELEASE 473k each) |
| Rows | 473,106 deleted, 473,161 written |
| Peak RSS | 642 MB |
| WAL | ≥ 1.65 GB (partial: counted from 21 min in) |
| Rate | slowed from ~1.1 to ~2.3 min per month of data as it ran |
| Reads on the same DB, every 10 s (365 samples) | station entries median 1.89 s (idle 1.9 s), max 2.17 s; monitor list 0.39 s, max 0.46 s |

The slowdown is the 12 `LatestEntry` rows updated once per value inside one
transaction: their dead versions can't be pruned until the commit, so each update
walks a longer chain. Readers were not slowed (MVCC), but on production, 21
stations would mean about 23 or more hours of back-to-back transactions of over an
hour each. Each holds back vacuum on the shared entry tables, and each is lost
in full when the connection drops.

CIMIS's limit (probed live, single station): a request may return at most
**5,020 records, where a record is one station-hour**. 366 days for one station
is refused with HTTP 400 `[ERR2112-DATA VOLUME VIOLATION] The report request
exceeds the maximum data limit of 5020 records. Your request: 8784 records.`;
183 days with all 12 items passes, so data items don't count. CIMIS's docs
(cimis.water.ca.gov, `/web-api/rest-api/latest`, a JS bundle) list ERR2112 with
the number as a placeholder; their only rate guidance is a 503 "The CIMIS service
is currently experiencing high traffic ... Please wait and retry your request."
The 1,750 figure in the cimir R package is third-party and doesn't hold for this
endpoint. A month per request fetched station 80's whole history in 59 calls and
122 s with 1 s pauses, no errors.

Nothing in the history explains the one-call-per-date fetch:
`import_cimis_history` (1bf5289b) reused the daily ingest, and the restamp copied
the loop.

The summaries rebuild that follows the re-stamp is measured in "Summaries
rebuild" below.

## Goals

- Every transaction is short (seconds), whatever the station's history length.
- A dropped connection, a kill, a stop or an API failure loses at most the chunk in
  flight, and running the same command again finishes the job correctly.
- About 41 CIMIS requests per full-history station instead of ~1,790, each with
  a timeout, retries with backoff, and a pause.
- Peak memory well under 1 GB: one chunk's records at a time.
- The same rows `handle_payload` would write, with the live ingest's validation.
- The output says what it is doing as it goes; the pause is tunable.
- A dry run cheap enough to run on production first that says what the real run
  will do.

## Non-goals

- No change to the live ingest's behavior (`import_cimis_data`,
  `finalize_cimis_data`) beyond a request timeout, nor to `import_cimis_history`.
- `rebuild_summaries` changes only in how much it holds in memory (below), not in
  what it writes.
- No saved progress, no new model or migration.
- No speed target: defaults favor a quiet database over a fast run.

## Anti-goals

- An hour lost or duplicated at a chunk edge, a DST day, or on a re-run.
- A chunk boundary the user can choose (a `--start`/`--end`), which could put an
  edge where the two stamps disagree.
- Writing rows the live ingest would refuse (`Qc == 'N'`, a value that doesn't fit
  the column, an empty value).

## Approaches

- **A. Short independent chunks (chosen by the user).** One request and one short
  transaction per chunk, with boundaries only where the old and new stamps agree.
  Resume is a re-run. Small memory, short transactions, many small WAL bursts with
  pauses between.
- **B. One cheap transaction per station.** Bulk delete and bulk insert of a
  station's whole history, then one `LatestEntry` rebuild. Simpler, but still one
  burst of ~470k deletes and inserts per station (likely a minute or more, ~0.5 GB
  of WAL at once), the whole history held in memory, and a dropped connection
  redoes the station.
- Not considered further: calendar-month chunks with a stored resume point. Under
  the legacy stamps a winter month's edge is ambiguous (see below), so it needs
  saved progress (a new table) and breaks if chunks ever run out of order.

## The design

### Chunk boundaries

Legacy stamps are the end of the hour on the Pacific wall clock; new stamps are
the start of the hour in fixed PST (`CIMIS_TZ`). Under daylight time (PDT) the two
are the same instant for every label: `(D, H)` is `H:00 PDT` = `(H-1):00 PST`.
Under standard time (PST) the legacy stamp is one hour later, so the instant
`D 00:00 PST` holds the legacy `(D-1, 2400)` or the new `(D, 0100)`, depending on
which regime that date is in. That ambiguity is why the window runs through today
now.

A chunk may therefore start only on the first stored date, or on the 1st of a
month whose 00:00 Pacific is PDT (April through October 1sts, and November 1st,
which is never after the fall-back Sunday). Within those, each chunk is one
calendar month. The months whose 1st is PST (December through March) join the
chunk before them, so each winter is one chunk from November 1st through March 31st
(at most 152 days = 3,648 station-hours, under the 5,020 limit). The last chunk
ends today, as the window does now. The planner also asserts every chunk is at most
209 days (5,020 / 24).

For a chunk `[A, B]` whose start and end+1 are boundaries, the legacy instants of
its labels `[(A, 0100), (B, 2400)]` and their new instants are the same closed
interval `[A 01:00 PDT, B+1 00:00 PDT]`. Adjacent chunks' intervals don't meet.
So deleting the interval and writing the chunk's new rows gives the same result
whether the chunk was legacy, already re-stamped, or half of each, in any order.
The first chunk, which may start in winter, keeps today's handling of its first
instant.

The planner works from the station's first stored date (`first_stored_date`,
unchanged), which a re-stamp doesn't move, so a re-run plans the same chunks.

**Today is read again, never fixed at the start** (my call). A station takes
minutes, so a run can cross Pacific midnight; a last chunk ending on the old
today would, in PST, delete the new day's new-style 0100 row without fetching it
(the hole the "through today" rule closes). So chunks are planned one at a time:
each next chunk runs from where the last ended to the next boundary or the
current today, whichever comes first, and the loop ends when a chunk ended on the
current today. Inside the transaction, just before the delete, today is read once
more; if it moved past the chunk's end, the chunk is rolled back and re-planned.

### Per chunk

1. One `get_hourly_data` request for the chunk's dates (start and end). For the
   two chunks holding yesterday and today, the quiet-window wait (below) comes
   before the request, and the request is made again, after another wait, when
   the clock entered a quiet window during it.
2. `check_answer` for the chunk's dates: each stored date must come back with at
   least as many distinct labels as it has distinct stored hours (Pacific hours
   1-23, as `stored_hours` counts them); otherwise the station stops
   before this chunk is written (`ShortAnswer`, naming each short date as
   `date (got of stored)`), with earlier chunks committed. CIMIS answers all 24
   labels of a date, future hours included with empty values, so a full answer
   always passes; a date answered in part no longer slips through.
3. Turn records into rows with the live ingest's rules: one function shared with
   `handle_payload` (below). A malformed record is counted as skipped, with a
   Sentry event, as now; the readings it yielded before the error are kept, as
   `handle_payload` keeps the ones it already saved. Rows are deduplicated on (entry type, timestamp), last
   one wins, as the live upsert would leave them.
4. In one transaction:
   - Clear `origin` on any entry pointing into the window (one UPDATE per entry
     table; CIMIS writes only RAW rows, so normally none), then delete the window
     with a single DELETE per table, not Django's collector (which loads every row
     into memory and deletes them in batches).
   - Bulk insert the rows (`bulk_create`, batches of 1,000) with
     `update_conflicts=True` on the entry unique key, updating `value` and
     `modified`. A row the live ingest committed into the window after the delete
     is updated rather than aborting the chunk.
   - If any of the station's `LatestEntry` rows for the CIMIS entry types points at
     a timestamp in the window, rebuild them (as `rebuild_latest_entries` does now).
5. Print the chunk: dates, rows deleted, rows written, records skipped, request and
   transaction time.
6. Pause `--pause` seconds (default 5), unless it was the station's last chunk.

The two chunks that hold yesterday and today are where the live ingest writes.
Before fetching either, the command waits while the minute is :40–:49 (the
`:45` import) or the UTC time is 12:00–12:09 (`finalize_cimis_data`), printing that
it is waiting. Waiting after the fetch instead would write an answer read before
the live task ran, wiping the hours or QC revisions it had just written (for
yesterday's labels nothing re-fetches them), so when the clock is in a quiet
window once the answer has arrived, the command waits again and fetches again
before writing. With the upsert, a collision never fails the re-stamp. The live
side is unchanged: if it read a legacy row that the chunk then deletes, its
`save()` falls back to an INSERT and raises `IntegrityError`, which ends that
hourly import run for every station; the next run self-heals it, as documented
now. The waits keep that to a chunk-sized window that rarely meets an import.

### Shared record rules

`CIMIS.readings(record)` yields `(EntryModel, timestamp, value)` for each item the
live ingest would save: present, `Qc != 'N'`, a non-empty value that
`fits_field`. `handle_payload` becomes a loop over it calling `create_entry`, with
unchanged behavior. The re-stamp builds its rows from the same function with
`initialize_entry`, so position, location, sensor, stage and processor come from
the same place.

### The CIMIS client

`CIMISAPI` gets a timeout (connect 10 s, read 120 s) and retries each request on
connection errors, timeouts, HTTP 429 and 5xx (CIMIS documents a 503 for high
traffic), on a body cut off mid-read (`ChunkedEncodingError`) and on a 2xx whose
body isn't JSON: 4 retries with backoff of 10, 30, 90 and 270 s, each logged. The
`CIMISError` raised when they run out is chained to the last error (`from err`). A 4xx other
than 429 is not retried and raises with CIMIS's error text (so an ERR2112 says
what CIMIS said). When retries run out, the station stops with its finished
chunks committed, and the command goes on to the next station and lists the
failures, as now. Retries are opt-in (`CIMISAPI(retries=...)`); the restamp turns
them on. The live tasks get the timeout only (my call): today a hung request would
hold a Huey worker forever, while retries with this backoff could hold one for
about 17 minutes and overlap the next `:45` run.

### Stopping cleanly

SIGINT, SIGTERM and SIGHUP set a flag. The command finishes the chunk in flight
(a few seconds), writes nothing more, prints where it stopped and that a re-run
finishes the job, and exits non-zero (`CommandError`, which the wrapper already
catches and lists). A dropped `heroku run` connection ends the dyno whatever the
command does (SIGHUP, then SIGTERM and SIGKILL), so the goal is a clean stop, not
carrying on: output errors after a hang-up (a closed pipe) are ignored so the
chunk still commits. A harder end (SIGKILL, a dropped database connection) rolls
the chunk's transaction back; the database is left with whole chunks only.
Running the steps detached (`heroku run:detached`) would survive a dropped
terminal; that's the wrapper's choice, and this command is safe either way.

### Resume

Run the same command again. Finished chunks are rewritten to the same rows
(correct, and cheap at a few seconds each), so a station is resumed by
restarting it. With one station per command, as the wrapper runs them, a drop
costs at most one station's minutes. There's no `--from`: a user-chosen start is
the anti-goal above, and the time saved is small.

### The dry run

`--dry-run` makes the same requests with the same pauses and retries, runs
`check_answer` for every chunk, and prints each chunk with the rows the real run
would delete, the labels it got and the malformed records the real run would skip
(it builds the rows, without writing them). It writes nothing. It doesn't wait for
the quiet windows, since it writes nothing. It costs about as much API
time as the real run (41 requests for a 5-year station) and almost no
database time: a count per chunk. That checks the API's answers before the real
run, which is its point.

### Output

Per station: the first stored date, the planned chunks (their count, then one
`    {start}..{end}` line each), then one line per chunk
as above, then the station's totals (rows in the window per entry type, rows
written, records skipped, time). The existing summary lines stay; the per-chunk
lines are added. The wrapper (data-dashboard's `post_deploy.py`, outside this
repo) calls the command with `call_command` and relies on `CommandError` for
failures, which stays.

### Command interface

- Unchanged: `--monitor` (repeatable, required), `--dry-run`.
- New: `--pause SECONDS` (default 5): after every chunk, and between stations.
- Changed behavior: an API error or short answer stops that station after its
  finished chunks (today it writes nothing); the command still lists failures
  and exits non-zero. A stop signal ends the run after the chunk in flight.

## Summaries rebuild

The step after the re-stamp runs, per station, `rebuild_summaries(first stored
date, today + 1, monitor_id=<station>, monitors_only=True)`. Measured for station
80 on the re-stamped private copy (5 years, 11 summarized types):

| | `rebuild_summaries`, one station |
|---|---|
| Wall time | 123 s |
| Queries | 5,722 (SELECT 3,817, INSERT 1,897) |
| Longest open transaction (sampled every 5 s) | ~10 s |
| WAL | 431 MB |
| Reads on the same DB | entries median 1.92 s, monitor list 0.39 s (idle 1.9 / 0.39) |
| **Peak RSS** | **1,796 MB** |

The database side needs no change: two minutes per station, short transactions,
reads unaffected. Memory does: the sync path calls `backfill_monitor_hours` once
for the whole range, which loads every row of every summarized type for 5 years
and builds every hourly summary (~470k objects) before one `bulk_create`. That is
over the 1 GB dyno and would swap (R14) or be killed.

**Change (the user chose this):** `rebuild_summaries`' sync monitor path
(`_backfill_monitor_summaries`) calls `backfill_monitor_hours` one Pacific month at
a time (`iter_period_starts('month', ...)`, clipped to the range), so it holds one
month's rows. Month starts are whole hours and hours never span two months, so
the rows written are the same. The `--async` path, the region path and the
rollups are unchanged.

Measured the same way after the change (station 80, after the chunked re-stamp):
**peak RSS 367 MB** (was 1,796), 87 s (was 123), 6,708 queries, 427 MB of WAL, no
transaction long enough for the 5 s sampler to see, reads unaffected (entries
median 1.82 s, monitor list 0.38 s).

## Tests

- Planner: boundaries only on PDT month starts or the first stored date; each
  winter one chunk; no chunk over 209 days; chunks cover every date from the first
  stored date through today exactly once; the same plan before and after a
  re-stamp.
- A full run gives exactly the rows (per entry type: timestamp, value) of today's
  single-pass code on the same records, across a boundary, a spring-forward day, a
  fall-back day (including 2026-11-01, a boundary that is also the fall-back day),
  2400 hours, and a first stored date in winter.
- Order and re-runs: chunks in reverse, one chunk run twice, a finished station
  run again, and a run stopped after chunk k then re-run all end with the same
  rows. A chunk that fails mid-transaction leaves only whole chunks.
- Equivalence: the same records through `handle_payload` and through the
  re-stamp give the same rows (type, timestamp, value, position, location, sensor,
  stage, processor), including `Qc == 'N'`, a wild value, an empty value, a
  missing item and a malformed record.
- Live race: a new-style row committed in the last chunk's window after its
  delete is updated, not an error.
- `LatestEntry` points at existing entries with the newest timestamps, including
  for a station whose newest row is in an early chunk.
- Client: timeout passed; retries on connection error, timeout, a cut-off body,
  a non-JSON 2xx, 429, 503 with backoff (sleep patched); no retry on another 4xx,
  whose text is raised; gives up after 4 retries, chained to the last error.
- Answer check: a date answered in part is a short answer; full answers on the
  DST days pass.
- Live chunks: the wait comes before the fetch, and a quiet window entered during
  the fetch makes it fetch again, writing the second answer.
- Command: the planned chunks and per-chunk output, `--pause`, a stop signal ends
  after the chunk (also one during the pause between stations, before the next
  station), the dry run writes nothing and reports per chunk with its skips,
  existing command tests kept.
- Rebuild: the sync monitor path calls `backfill_monitor_hours` once per Pacific
  month, clipped to the range, and writes the same hourly rows as one call over
  the whole range (a range starting and ending mid-month, across a DST change).

## Measurements (the built code)

Local, 2026-11-28, the same private container reset from the seed (legacy stamps,
10.9M rows, station 80 = 473k rows), the **real CIMIS API**, defaults (`--pause 5`).
Probes: reads every 10 s on a private web server on the same DB, a live-style
writer (`handle_payload` of a recent record) every 20 s, the oldest open
transaction every 5 s, WAL by LSN, peak RSS.

| | today's code | built code |
|---|---|---|
| CIMIS requests | 1,793 | 41 (one per chunk) |
| Dry run | ~15 min of API, 566 MB | 237 s (30 s of API, the rest pauses), 1,009 queries, no WAL, 363 MB |
| Real run, wall time | 75 min (+ ~15 min of API before it) | 299 s |
| Longest transaction | 75 min | 4.1 s (the 5-month winter chunk); summer months ~0.8 s; 49 s of writes in all |
| Queries | 3,317,038 | 2,305 |
| WAL | ≥ 1.65 GB, in one transaction | 1.17 GB over 5 min, in 41 commits |
| Peak RSS | 642 MB | 390 MB |
| Reads (entries / monitor list) | median 1.89 / 0.39 s | median 1.82 / 0.37 s (idle 1.9 / 0.39) |
| Live-style writes | not tested | 17, slowest 0.02 s, no errors (no lock waits) |
| Re-run of the finished station | — | 417 s (CIMIS was slower: 142 s of fetch), the same rows |

Result check, independent of the code: the station's rows after the run equal the
saved CIMIS history with the live rules applied by hand (`Qc == 'N'`, empty and
too-wide values dropped; `parse_timestamp`): no row missing or extra in any of the
12 types, every value equal (values ending in 5 stored rounded half up, as
`create_entry` stores them).

The retries were exercised by accident: a first dry run from a container that
couldn't resolve DNS failed its first request 5 times (10, 30, 90, 270 s), reported
`failed after 0 finished chunk(s)` and wrote nothing, in 8 minutes.

### The pause

The default stays **5 s**. A chunk's transaction is about 1 s (4 s for a winter
chunk) and its request about 1 s, so with the pause the database writes for
roughly a sixth of the run at most, and never holds a transaction long enough to
matter to vacuum or to the live ingest. A longer pause only lengthens the run;
`--pause 10` is a reasonable choice if production's database proves slower than
expected.

### What the website should feel like

No different. Reads on the same tables were at their idle times through every
run, writes from a live-style writer never waited, and no transaction lasted more
than about 4 s. The cost is WAL: ~1.2 GB per full station, spread over its run
(~4 MB/s), well within the production database's IOPS.

## Production

This is for a production deploy step: after deploying, run `restamp_cimis` per
station, then the summaries rebuild per station, as now. The command's interface
changes as listed above (`--pause`, per-chunk output, a failed station keeping
its finished chunks, the stop message).

Estimate with the defaults. Production's database is slower than this machine, so
allow 2–3x for the writes (local: ~50 s per full station), and CIMIS varies
(30–140 s of fetch per station here):

| Step | per full-history station | all 23 stations |
|---|---|---|
| Dry run | 4–7 min | ~1.5–2.5 h |
| Re-stamp | 5–10 min | ~2–3.5 h, plus up to 10 min per station when the wrapper waits out :40–:50 |
| Summaries rebuild | 2–5 min (87 s here) | ~1–2 h |

The two short stations (#270 Tulare COS, 9 chunks; #269 Los Banos II, 9 chunks)
take about a minute each per step. A run can be split anywhere: by step (dry run,
re-stamp, rebuild in separate sessions), and within the re-stamp by station (e.g.
about 7 stations per hour-long session). A dropped session costs at most the
station in flight, which the next session runs again from its start.

## Left to the builder

- Names of the planner and chunk functions; how output is formatted.
- Final `--pause` default and retry timings: kept at 5 s and 10/30/90/270 s (see
  "The pause").
