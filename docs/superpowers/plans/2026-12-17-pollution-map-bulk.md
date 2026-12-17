# Pollution Map Bulk Files Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Fill PM2.5 and CARB scores for facilities CARB's per-facility endpoint answers empty, from the Pollution Mapping Tool's two bulk files.

**Architecture:** Client functions in `camp/apps/emissions/importers/pollution_map.py` discover, download and index the bulk files into rows shaped like the crawl's rows. `import_pollution_map` gains a `fill_from_bulk(report)` step, run alone with `--bulk` or at the end of a full crawl. The audit counts a new `bulk:R` mark.

**Tech Stack:** Django, `requests`, stdlib `csv`, pytest with `django.test.TestCase`.

**Spec:** `docs/superpowers/specs/2026-12-17-pollution-map-bulk-design.md`

## Global Constraints

- Plain `assert` in tests; `pytest.raises` for exceptions. Tests inherit `django.test.TestCase` and use fixtures `['regions.yaml', 'emissions.yaml']` like `ImportCommandTests`.
- Never `git add -A`; list files. No AI attribution in commits.
- Requests go through the existing `_get(url, label)` (retries, browser User-Agent). No new dependencies.
- Bulk row used for a year only when its PM total matches `record.pm` by the crawl's rule: `abs(a - b) <= max(Decimal('0.01') * max(abs(a), abs(b)), PM_ROUNDING)`.
- Marks: `bulk:R` (`max_length` 32 holds `bulk:a24_cei_facems_geoid`). `done_marks(report)` = `[R, empty:R, bulk:R]`.
- Run tests with the worktree harness:
  `docker compose -f /home/derek/dev/ccac/sjvair.com/docker-compose.yml --project-directory /home/derek/dev/ccac/sjvair.com run --rm -T -e DATABASE_URL=postgis://sjvair:changeme@db:5432/sjvair_pmbulk -v $PWD:/app test pytest <paths> -q -p no:cacheprovider --create-db`

## Review Focus

- A facemsall geoid-year listed twice with different PM2.5: the candidate matching our PM wins, never the first blindly (test in Task 2).
- An oil/gas row that is a slice (PM total far below ours) must not be written (test in Task 2).
- Existing crawl tests must not start making bulk requests their fake `requests.get` can't answer: the fake serves both bulk files (header-only by default) (Task 2).
- A bulk download failure at the end of a full crawl must not lose the crawl's stamp (test in Task 2).
- A facility already `bulk:R` whose years no longer match goes back to `empty:R` without nulling values (test in Task 2).

---

### Task 1: Bulk file client

**Files:**
- Modify: `camp/apps/emissions/importers/pollution_map.py`
- Test: `camp/apps/emissions/tests/test_pollution_map.py` (`ClientTests`, new `BulkClientTests`)

**Interfaces:**
- Produces:
  - `bulk_mark(report: str) -> str` → `f'bulk:{report}'`; `done_marks(report)` now also returns it. `mark_report` already handles any `prefix:` mark.
  - `discover_bulk_files(html: str, report: str) -> tuple[str | None, str | None]`: (facemsall URL, oil/gas URL), absolute (`MAP_URL + 'data/' + name`). Prefix = `report.split('_')[0]` (e.g. `a24`). facemsall: regex `data/({prefix}_facemsall\d{4}_\d{2}_\d{2}[a-z]?\.txt)`, max of the matches; oil/gas: `data/({prefix}_facemsone_oilgastable\.txt)`. Strip comments first, exactly as `discover_report` does (factor the stripping into `_active_html(html)` and use it in both).
  - `parse_bulk(text: str, kind: str) -> list[dict]`: `kind` is `'facemsall'` or `'oilgas'`. CSV via `csv.DictReader`. Returns rows with the crawl's keys: `GEOID` (`CO_AB_DIS_FACID`, no year), `YEAR` (int), `PMT`, `PM2_5T`, `CANC_SCORE`, `CHRON_SCORE`, `ACUTE_SCORE` (Decimal or None for `''`). facemsall maps `PM`→`PMT`, `PM2_5`→`PM2_5T`, and GEOID = the file's `GEOID` minus its `YEAR_` prefix; rows whose GEOID ends in `_` are dropped. oil/gas builds GEOID from `CO`, `AB`, `DIS`, `FACID`. Missing required columns → `ReportError`. A value that isn't a number → `ReportError`.
  - `fetch_bulk(report: str) -> dict[tuple[str, int], list[dict]]`: reads the map page (`_get(MAP_URL, 'map page')`), discovers both URLs, downloads each with `_get`, decodes `response.content` as UTF-8 falling back to cp1252, and indexes rows by `(GEOID, YEAR)`: facemsall rows first, then oil/gas rows, file order kept. A URL not found on the page → `FetchError('bulk file not on the map page: facemsall')` (or `oilgas`).

- [ ] **Step 1: Write failing tests** in `test_pollution_map.py`:
  - `test_discover_bulk_files_picks_newest_for_the_release`: html holding `./data/a23_facemsall2025_11_18a.txt`, `./data/a24_facemsall2026_01_02a.txt`, `./data/a24_facemsall2026_06_01a.txt`, `// ./data/a24_facemsall2026_09_09a.txt` (commented), `./data/a24_facemsone_oilgastable.txt`, `./data/a23_facemsone_oilgastable.txt`; with `'a24_cei_facems_geoid'` assert `== (MAP_URL + 'data/a24_facemsall2026_06_01a.txt', MAP_URL + 'data/a24_facemsone_oilgastable.txt')`.
  - `test_discover_bulk_files_missing_is_none`: html without them → `(None, None)`.
  - `test_parse_bulk_facemsall`: two-row CSV (quoted header like the real file, columns `YEAR,FAC_ID,GEOID,PM,PM2_5,CANC_SCORE,CHRON_SCORE,ACUTE_SCORE`; rows `"2024","1","2024_15_SJV_SJU_2076","20.1","16.798","1.5","",""` and `"2024","2","2024_54_SJV_SJU_","1","1","","",""`) → one row; `row['GEOID'] == '15_SJV_SJU_2076'`, `row['YEAR'] == 2024`, `row['PMT'] == Decimal('20.1')`, `row['PM2_5T'] == Decimal('16.798')`, `row['CHRON_SCORE'] is None`.
  - `test_parse_bulk_oilgas`: columns `FAC_ID,YEAR,CO,AB,DIS,FACID,PMT,PM2_5T,CANC_SCORE,CHRON_SCORE,ACUTE_SCORE`, row `"104012",2024,15,"SJV","SJU",1547,40.0,32.931,,,` → `GEOID == '15_SJV_SJU_1547'`, `PM2_5T == Decimal('32.931')`.
  - `test_parse_bulk_missing_column_is_a_report_error` and `test_parse_bulk_bad_number_is_a_report_error` (`PM2_5` = `"abc"`), both `pytest.raises(pollution_map.ReportError)`.
  - `test_fetch_bulk_indexes_both_files_facemsall_first`: patch `requests.get` to serve a map page naming both files and the two CSVs (same geoid-year in both); assert `fetch_bulk('a24_cei_facems_geoid')[('15_SJV_SJU_1547', 2024)]` has 2 rows, the facemsall one first.
  - `test_fetch_bulk_missing_file_is_a_fetch_error`: map page without the oil/gas name → `pytest.raises(pollution_map.FetchError)`.
  - `test_done_marks_include_bulk`: `pollution_map.bulk_mark('a24_cei_facems_geoid') in pollution_map.done_marks('a24_cei_facems_geoid')` and `pollution_map.mark_report('bulk:a24_cei_facems_geoid') == 'a24_cei_facems_geoid'`.
- [ ] **Step 2: Run them; expect failures** (AttributeError on the new names).
- [ ] **Step 3: Implement** the interfaces above. Update the module docstring: the per-facility endpoint answers header-only for some facilities the map serves from two bulk files; `fetch_bulk` reads those (two requests per run).
- [ ] **Step 4: Run `camp/apps/emissions/tests/test_pollution_map.py`; expect all pass.**
- [ ] **Step 5: Commit** `pollution_map.py` and the test file: `Pollution map: read CARB's two bulk files`.

### Task 2: `--bulk` fill step, crawl hook, audit, docs

**Files:**
- Modify: `camp/apps/emissions/management/commands/import_pollution_map.py`
- Modify: `camp/apps/emissions/audit.py` (`pollution_map()`)
- Modify: `docs/manual-reruns.md` (the `import_pollution_map` section and its table row)
- Test: `camp/apps/emissions/tests/test_pollution_map.py` (`ImportCommandTests`), `camp/apps/emissions/tests/test_audit.py`

**Interfaces:**
- Consumes: Task 1's `bulk_mark`, `done_marks`, `fetch_bulk`, `FetchError`, `ReportError`.
- Produces:
  - `pm_matches(ours: Decimal, theirs: Decimal) -> bool` (module function in the command; the existing mismatch check in `apply` uses it).
  - `Command.fill_from_bulk(self, report: str) -> dict`: returns `{'filled': facilities marked bulk:R, 'years': years written, 'no_match': record years with candidates but none matching}`. Calls `pollution_map.fetch_bulk(report)` (lets FetchError/ReportError propagate). Facilities: `pollution_map.fetchable(Facility.objects)` marked `empty_mark(report)` or `bulk_mark(report)`. Per facility, per record with `pm` not None: first candidate in `index[(geoid, record.year)]` whose `PMT` is not None and `pm_matches(record.pm, PMT)`; write `pm25 = PM2_5T` and the three `SCORE_COLUMNS` from it. One `transaction.atomic()` per facility: `bulk_update` of matched records, then mark `bulk:R` if any matched, else `empty:R`. Values of unmatched years are never changed.
  - Option `--bulk` (`store_true`, help: `Only fill facilities CARB answered empty from the map's bulk files; no crawl`). With `--bulk`: `find_report`, `fill_from_bulk`; FetchError/ReportError → `CommandError(f'Could not read the bulk files: {error}')`; `stats.clear_caches()` when `filled`; print `{report}: {filled:,} facilities filled from the bulk files ({years:,} years), {no_match:,} years with no matching PM total`. No SourceImport. `--bulk` with `--limit`, `--facility` or `--refresh` → CommandError `--bulk can't be combined with --limit, --facility or --refresh`.
  - Crawl: when `full_run` and the loop finished (no CommandError, not interrupted), call `fill_from_bulk` before counting `remaining`/`failed_total`; on FetchError/ReportError write to stderr `Bulk files skipped: {error}` and continue. Add `bulk_filled` (the `filled` count, 0 when skipped or not a full run) to the stamp notes and print the same summary line as `--bulk` when it ran.
  - Audit `pollution_map()`: `bulk = marks.get(bulk_mark(report), 0)`; fetched = rows + bulk + empty; `unfetched = total - rows - bulk - empty - failed`; found text `f'{rows + bulk + empty:,}/{total:,} facilities fetched for {report} ({rows:,} with rows, {bulk:,} from bulk files, {empty:,} empty), {failed:,} failed; {_stamped(stamp)}'`; MISSING when `rows + bulk + empty == 0`; empty share `empty / (rows + bulk + empty)`. The NEEDED note and fix are unchanged.

- [ ] **Step 1: Make the existing tests bulk-aware.** In `ImportCommandTests.fake_get`, serve bulk URLs before the geoid split: the map page `INDEX` must name `./data/a24_facemsall2026_06_01a.txt` and `./data/a24_facemsone_oilgastable.txt` (add them to `INDEX` if absent, or to `self.index` in setUp); serve `self.bulk_bodies.get('facemsall', FACEMSALL_HEADER)` / `self.bulk_bodies.get('oilgas', OILGAS_HEADER)` with `content=` bytes as well as `text=`; `self.bulk_status` (default 200) for both. Header constants hold the column lists used in Task 1's tests. Run the existing suite; all pass.
- [ ] **Step 2: Write failing tests** (facility geoids from the existing fixture; `15_SJV_SJU_2` answers empty in setUp; give its 2024 record `pm=Decimal('20')` in the test if the fixture doesn't):
  - `test_bulk_fills_an_empty_facility_and_marks_it_bulk`: crawl once (marks `empty:R`), then set facemsall body with a 2024 row PM 20.1 / PM2_5 16.798 for `15_SJV_SJU_2`; `run_command(bulk=True)`; record 2024 `pm25 == Decimal('16.798')`; facility mark `== 'bulk:' + REPORT`; output contains `1 facilities filled from the bulk files`.
  - `test_bulk_picks_the_candidate_matching_our_pm`: facemsall has two rows for the geoid-year: PM 480 / PM2_5 1.0, then PM 20 / PM2_5 16.0; oil/gas has PM 0.025 / PM2_5 0.02. Result `pm25 == Decimal('16.0')`.
  - `test_bulk_skips_slices_and_keeps_empty`: only an oil/gas row PMT 0.025 for a record with pm 20 → pm25 unchanged (None), mark stays `empty:R`, output `1 years with no matching PM total`.
  - `test_bulk_mark_goes_back_to_empty_when_nothing_matches_and_keeps_values`: facility marked `bulk:R` with pm25 16.0; bulk files now hold no row for it → mark `empty:R`, pm25 still `Decimal('16.0')`.
  - `test_bulk_ignores_facilities_with_rows`: a facility marked plain `R` is untouched even if a bulk row exists.
  - `test_bulk_download_failure_is_a_command_error`: `self.bulk_status = 404`, `run_command(bulk=True)` raises `CommandError`.
  - `test_bulk_cannot_combine_with_limit`: `pytest.raises(CommandError)` for `bulk=True, limit=1`.
  - `test_full_crawl_runs_the_bulk_step_and_stamps_it`: full crawl with a matching facemsall row → mark `bulk:R` and `SourceImport.objects.latest('pk').notes['bulk_filled'] == 1`.
  - `test_full_crawl_survives_a_bulk_failure`: `self.bulk_status = 404`; full crawl still creates its SourceImport with `notes['bulk_filled'] == 0`; `'Bulk files skipped' in self.err.getvalue()`.
  - `test_limited_crawl_does_not_run_the_bulk_step`: `limit=1` → no bulk URL in `self.requested_urls()`.
  - In `test_audit.py`: `test_pollution_map_counts_bulk_marks`: marks giving rows 90, bulk 6, empty 4 plus a complete stamp → step OK, `'(90 with rows, 6 from bulk files, 4 empty)' in step.found`; with bulk 0 and empty 10 the share is 10% → NEEDED. Follow the file's existing helpers for creating facilities and stamps.
- [ ] **Step 3: Run them; expect failures.**
- [ ] **Step 4: Implement** the interfaces above. Keep `apply`'s behavior unchanged except for using `pm_matches`.
- [ ] **Step 5: Update `docs/manual-reruns.md`:** in the `import_pollution_map` section add the `bulk:R` mark (filled from the map's bulk files, used only where the file's PM total matches our CEIDARS PM), that a full crawl ends with the bulk step, and `heroku run -a <app> -- python manage.py import_pollution_map --bulk` (seconds, two downloads) to fill without recrawling. In the table row's notes add "ends by filling empties from CARB's bulk files".
- [ ] **Step 6: Run** `camp/apps/emissions/tests/ -n 4 --dist loadscope` and `python manage.py makemigrations --check --dry-run` (no model change expected); all pass.
- [ ] **Step 7: Commit** the command, audit, docs and both test files: `Pollution map: fill CARB's empty answers from the bulk files`.
