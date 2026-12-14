# Facility PM2.5 (CARB Pollution Mapping Tool) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Execution:** subagent-driven, Sonnet implementers, worktree `.claude/worktrees/emissions-pm25` on branch `feature/emissions-pm25`. Every implementer starts with `cd /home/derek/dev/ccac/sjvair.com/.claude/worktrees/emissions-pm25 && git rev-parse --show-toplevel && git branch --show-current` and commits only there.

**Goal:** Add CARB's facility PM2.5 (every year we hold) to the Facility Emissions Explorer as the default criteria pollutant, check our toxic weights against CARB's risk scores, and add acute-weighted toxics.

**Architecture:** `importers/pollution_map.py` holds the pure parts (report discovery from the map page, the per-facility URL, a tolerant parser for the `( ... );` body, a throttle-free fetch with retry/backoff, Spearman rank agreement). `import_pollution_map` walks the facilities we hold, one request per facility at most once a second, writes `EmissionsRecord.pm25` and CARB's three risk scores (audit-only columns) per matched year, and marks the facility with the release it fetched (`Facility.pollution_map_report`) in the same transaction. Rank agreement is computed from the stored scores, so it covers every run of a release, and `audit.py` reports coverage and agreement.

**Tech Stack:** Django/PostGIS, requests, json (with `parse_float=Decimal`), django.test.TestCase. No pandas/scipy.

**Spec:** `docs/superpowers/specs/2026-12-14-emissions-pm25-design.md`

## Global Constraints

- PM2.5 in tons/yr as `EmissionsRecord.pm25` (DecimalField like `pm`: `max_digits=25, decimal_places=15, null=True, blank=True`; null = unknown, never 0 for unknown).
- Endpoint: `https://www.arb.ca.gov/app/json/json03.php?geoid=%27{CO}_{AB}_{DIS}_{FACID}%27&rpt={report}&json=y`, e.g. `geoid=%2710_SJV_SJU_1%27&rpt=a24_cei_facems_geoid`. AB from `ceidars.AIR_BASINS` (`{'SJU': 'SJV', 'KER': 'MD'}`); a facility whose district isn't there is skipped and counted.
- Body: `([` header row `,` data rows `]);`. Header (live, 2026-12-14) includes `YEAR, CO, AB, DIS, FACID, PMT, PM10T, PM2_5T, ..., ACUTE_SCORE, CHRON_SCORE, CANC_SCORE, GEOID`. Numbers like `.716`, `null`. Unknown facility = header only. Unknown report = `([\n]\n]);` (not valid JSON).
- Match key: (CARB county number, district, FACID, year) = `Facility.county_code`, `Facility.air_district.external_id`, `Facility.facid`, `EmissionsRecord.year`. Never create a Facility or EmissionsRecord.
- Etiquette: requests start at least `--pause` seconds apart (default `1.0`), only facilities we hold, browser User-Agent `Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36`, `timeout=60`.
- Report prefix: discovered from the map page (`https://www.arb.ca.gov/carbapps/pollution-map/`), the last active (uncommented) `rpt=a{yy}_cei_facems_geoid`; pinned fallback `PINNED_REPORT = 'a24_cei_facems_geoid'`. A report whose first response doesn't parse with the required columns is a `CommandError`.
- Resume state: `Facility.pollution_map_report` (the release last fetched), written in the same transaction as that facility's values, so a stop between facilities never leaves a facility marked without its values, and what's left is one query.
- CARB's `CANC_SCORE` / `CHRON_SCORE` / `ACUTE_SCORE` are stored only for the audit's rank agreement (`carb_cancer_score`, `carb_chronic_score`, `carb_acute_score`); never serialized, shown or put in the API.
- `DEFAULT_CRITERIA = 'pm25'`. PM2.5 exists for every year we hold: no year gate, no fallback, no oil & gas history field.
- Copy: PM2.5 is CARB's estimate from each facility's total PM (particle-size profiles per source type), not a facility-reported value. CARB attribution only on the About page.
- Conventions: `_()` first positional verbose name; no aligned `=`; `django.test.TestCase` with plain `assert`, `pytest.raises`; tests never hit the network (patch `camp.apps.emissions.importers.pollution_map.requests.get` and `...pollution_map.time.sleep`); never `git add -A`/`.`; no AI attribution.
- Tests: `docker compose -f /home/derek/dev/ccac/sjvair.com/docker-compose.yml --project-directory /home/derek/dev/ccac/sjvair.com run --rm -T -e DATABASE_URL=postgis://sjvair:changeme@db:5432/sjvair_pm25 -v /home/derek/dev/ccac/sjvair.com/.claude/worktrees/emissions-pm25:/app test pytest <paths> -q -p no:cacheprovider --create-db` (written `TEST <paths>` below; add `-n 4 --dist loadscope` for broad runs). makemigrations: same with service `web` and `python manage.py ...`.

## Review Focus

1. A long crawl is killed (dyno restart, Ctrl-C) partway: re-running resumes at the next unfetched facility, and no facility is marked fetched without its values. (Task 3: `test_resume_skips_fetched_facilities`, `test_failed_facility_is_not_marked`.)
2. CARB moves to a new report and the page still names the old one, or the report name is wrong: the first response (`([\n]\n]);`) stops the run with a `CommandError` before anything is written. (Task 3: `test_broken_report_is_a_command_error`.)
3. CARB is down or rate-limits us: 429/5xx/connection errors retry with backoff (honoring `Retry-After`), then count as failed; 10 failures in a row stop the run. (Task 2: `test_fetch_retries_then_raises`; Task 3: `test_stops_after_consecutive_failures`.)
4. A re-fetch (`--refresh`) after CARB drops a year from a facility: that record's `pm25` and scores go back to null. (Task 3: `test_refresh_clears_years_carb_dropped`.)
5. A row with total PM but `PM2_5T` null stays null (unknown), not 0, so the facility lands in "unreported", not at the bottom of a ranking. (Task 2: `test_parse_response` null case; Task 4: `test_null_pm25_is_unreported`.)

---

### Task 1: Fields, migration, and the PM2.5 pollutant

**Files:**
- Modify: `camp/apps/emissions/models/facilities.py` (Facility fields; EmissionsRecord criteria block)
- Create: `camp/apps/emissions/migrations/0002_pm25.py` (makemigrations)
- Modify: `camp/apps/emissions/pollutants.py`, `camp/apps/emissions/stats.py` (`CACHE_VERSION = 3` only), `camp/api/v2/emissions/serializers.py` (`'pm25'` after `'pm10'`), `camp/api/v2/meta/tests/catalog_snapshot.json` (new `facility-pm25` entry)
- Test: `camp/apps/emissions/tests/test_stats.py` (`PollutantTests`), `camp/apps/emissions/tests/test_models.py`
- Also commit: `docs/superpowers/specs/2026-12-14-emissions-pm25-design.md`, `docs/superpowers/plans/2026-12-14-emissions-pm25.md`

**Interfaces:**
- Produces: `EmissionsRecord.pm25` (as Global Constraints, `_('PM2.5 (tons/yr)')`); `EmissionsRecord.carb_cancer_score`, `carb_chronic_score`, `carb_acute_score` (`FloatField(..., null=True, blank=True)`, verbose names `_("CARB cancer score (audit only)")` etc.); `Facility.pollution_map_report` (`CharField(_('Pollution map report fetched'), max_length=32, blank=True, default='')`).
- Produces in `pollutants.py`: `PM25 = Pollutant('pm25', 'PM2.5', 'Fine particulate matter under 2.5 microns')`, first in `CRITERIA`. `DEFAULT_CRITERIA` stays `'nox'` here (Task 4 flips it).

- [ ] **Step 1: Write the failing tests**

```python
# PollutantTests (replace any `'pm25' not in POLLUTANTS` assertion)
def test_pm25(self):
    pm25 = POLLUTANTS['pm25']
    assert (pm25.label, pm25.unit) == ('PM2.5', 'tons')
    assert CRITERIA[0] is pm25

# test_models.py
def test_pm25_fields_default_empty(self):
    record = EmissionsRecord.objects.filter(year=2024).first()
    assert (record.pm25, record.carb_cancer_score, record.carb_chronic_score, record.carb_acute_score) == (None, None, None, None)
    assert record.facility.pollution_map_report == ''
```

- [ ] **Step 2: Run** `TEST camp/apps/emissions/tests/test_stats.py::PollutantTests camp/apps/emissions/tests/test_models.py` — expect FAIL (KeyError / AttributeError).
- [ ] **Step 3: Implement.** Replace the "CEIDARS has no facility-level PM2.5" comment with: `pm25` is CARB's Pollution Mapping Tool estimate from total PM (size profiles per source type), filled by `import_pollution_map`; the three `carb_*_score` columns are CARB's risk scores from the same response, kept only for the import audit's rank agreement and never shown. Comment on `pollution_map_report`: the report (release) last fetched for the facility, written with its values; the import's resume marker. Run makemigrations `emissions --name pm25`. `CACHE_VERSION = 3` with a one-line reason (totals gain a `pm25` key). Update the catalog snapshot by running `camp/api/v2/meta/tests/` and copying in the generated `facility-pm25` entry (label `PM2.5 (facilities)`, units `tons/yr`).
- [ ] **Step 4: Run** `TEST camp/apps/emissions camp/api/v2/emissions camp/api/v2/meta -n 4 --dist loadscope` — expect PASS (a test that enumerates `CRITERIA` keys gets `'pm25'` added; don't change what else it asserts).
- [ ] **Step 5: Commit** (the files above, plus the spec and plan) `feat(emissions): add facility PM2.5 field and pollutant`.

---

### Task 2: Pollution map client (discover, URL, parse, fetch, rank agreement)

**Files:**
- Create: `camp/apps/emissions/importers/pollution_map.py`
- Test: `camp/apps/emissions/tests/test_pollution_map.py` (`ClientTests`)

**Interfaces:**
- Produces:
  - `MAP_URL = 'https://www.arb.ca.gov/carbapps/pollution-map/'`, `ENDPOINT = 'https://www.arb.ca.gov/app/json/json03.php'`, `PINNED_REPORT = 'a24_cei_facems_geoid'`, `HEADERS = {'User-Agent': <the browser UA>}`, `SOURCE = 'pollution-map'`, `REQUIRED_COLUMNS = {'YEAR', 'CO', 'DIS', 'FACID', 'PMT', 'PM2_5T', 'CANC_SCORE', 'CHRON_SCORE', 'ACUTE_SCORE'}`, `BACKOFF = (5, 15, 45, 135)` seconds.
  - `class ReportError(Exception)` (body unparseable / columns missing), `class FetchError(Exception)` (gave up after retries, or a non-retryable status).
  - `discover_report(html: str) -> str | None`: the last `rpt=(a\d{2}_cei_facems_geoid)` outside `<!-- -->`, `/* */` (strip with `re.S`) and lines whose stripped text starts with `//`.
  - `geoid(facility) -> str | None`: `f'{county_code}_{AB}_{district}_{facid}'`, None when the district has no `ceidars.AIR_BASINS` entry.
  - `facility_url(geoid: str, report: str) -> str`: the exact URL in Global Constraints (`%27` quotes, `&json=y`).
  - `parse_response(text: str) -> list[dict]`: one dict per data row keyed by header; numeric values `Decimal`, `null` → None. Tolerant: whitespace, the `(` / `);` wrapper (`)` without `;` too), leading-dot numbers (`.716`, `-.5`) fixed only outside string literals. Raises `ReportError` when not a list, empty, or the header lacks `REQUIRED_COLUMNS`.
  - `fetch_facility(geoid: str, report: str) -> list[dict]`: `requests.get(url, headers=HEADERS, timeout=60)`; retries `requests.RequestException`, 429 and 5xx with `time.sleep(BACKOFF[i])` (or `Retry-After` seconds when given and larger), raising `FetchError` after the last; other non-200 → `FetchError` at once; returns `parse_response(response.text)` (`ReportError` propagates, not retried).
  - `rank_agreement(carb: dict, ours: dict) -> tuple[float | None, int]`: over keys in both with both values > 0, Spearman = Pearson of average ranks (ties averaged), pure Python; `(None, n)` when n < 3 or a rank series has zero variance.

- [ ] **Step 1: Write the failing tests.** Fixture strings at module top: `BODY` = a trimmed copy of the live response for `10_SJV_SJU_1` (header as Global Constraints plus two rows: 2024 with `PMT .235, PM2_5T .074, ACUTE .01972, CHRON .94039, CANC 1.31142`; 2023 with `PM2_5T null`), `EMPTY` = header only, `BROKEN = '([\n]\n]);'`, `INDEX` with `rpt=a23_cei_facems_geoid` on a `//` line, `rpt=a24_cei_facems_geoid` active, and an `a25` reference inside `<!-- -->`.

```python
def test_discover_report(self):
    assert pollution_map.discover_report(INDEX) == 'a24_cei_facems_geoid'
    assert pollution_map.discover_report('// rpt=a24_cei_facems_geoid\n/* rpt=a23_cei_facems_geoid */') is None

def test_facility_url(self):
    plant = Facility.objects.get(pk=1)
    assert pollution_map.geoid(plant) == '10_SJV_SJU_1'
    assert pollution_map.facility_url('10_SJV_SJU_1', 'a24_cei_facems_geoid') == (
        "https://www.arb.ca.gov/app/json/json03.php?geoid=%2710_SJV_SJU_1%27&rpt=a24_cei_facems_geoid&json=y")
    assert pollution_map.geoid(Facility.objects.get(pk=3)) == '15_MD_KER_2'

def test_parse_response(self):
    rows = pollution_map.parse_response(BODY)
    assert [row['YEAR'] for row in rows] == [2024, 2023]
    assert rows[0]['PM2_5T'] == Decimal('0.074') and rows[0]['CANC_SCORE'] == Decimal('1.31142')
    assert rows[1]['PM2_5T'] is None
    assert pollution_map.parse_response('  ' + EMPTY + '\n') == []

def test_leading_dot_inside_strings_is_left_alone(self):
    rows = pollution_map.parse_response(BODY.replace('"Four Bar C Farms Inc"', '"A,.5 Co"'))
    assert rows[0]['FNAME'] == 'A,.5 Co'

def test_broken_body_is_a_report_error(self):
    for text in (BROKEN, '<html>error</html>', '([["YEAR","CO"]]);'):
        with pytest.raises(pollution_map.ReportError):
            pollution_map.parse_response(text)

def test_fetch_sends_a_browser_user_agent(self):
    with patch.object(pollution_map.requests, 'get', return_value=MagicMock(status_code=200, text=BODY)) as get:
        assert len(pollution_map.fetch_facility('10_SJV_SJU_1', 'a24_cei_facems_geoid')) == 2
    assert 'Chrome' in get.call_args.kwargs['headers']['User-Agent']

def test_fetch_retries_then_raises(self):
    busy = MagicMock(status_code=503, text='', headers={})
    with patch.object(pollution_map.requests, 'get', return_value=busy) as get, \
            patch.object(pollution_map.time, 'sleep') as sleep:
        with pytest.raises(pollution_map.FetchError):
            pollution_map.fetch_facility('10_SJV_SJU_1', 'a24_cei_facems_geoid')
    assert get.call_count == 5 and [c.args[0] for c in sleep.call_args_list] == [5, 15, 45, 135]

def test_fetch_honors_retry_after_and_recovers(self):
    limited = MagicMock(status_code=429, text='', headers={'Retry-After': '30'})
    ok = MagicMock(status_code=200, text=BODY, headers={})
    with patch.object(pollution_map.requests, 'get', side_effect=[limited, ok]), \
            patch.object(pollution_map.time, 'sleep') as sleep:
        assert len(pollution_map.fetch_facility('10_SJV_SJU_1', 'a24_cei_facems_geoid')) == 2
    assert sleep.call_args.args[0] == 30

def test_rank_agreement(self):
    assert pollution_map.rank_agreement({1: 1, 2: 2, 3: 3}, {1: 10, 2: 20, 3: 30}) == (1.0, 3)
    rho, n = pollution_map.rank_agreement({1: 1, 2: 2, 3: 3, 4: 0}, {1: 30, 2: 20, 3: 10, 4: 5})
    assert (round(rho, 6), n) == (-1.0, 3)
    assert pollution_map.rank_agreement({1: 1}, {1: 1}) == (None, 1)
    assert pollution_map.rank_agreement({1: 1, 2: 1, 3: 1}, {1: 1, 2: 2, 3: 3})[0] is None
```
(`fixtures = ['regions.yaml', 'emissions.yaml']` for the facility tests, as the other emissions tests load them.)

- [ ] **Step 2: Run** `TEST camp/apps/emissions/tests/test_pollution_map.py` — expect FAIL (ModuleNotFoundError).
- [ ] **Step 3: Implement.** Module docstring: what the endpoint is (the map's marker popups), one call per facility returns every year 2008 on, PM2.5 is CARB's estimate from total PM, there's no bulk form (a `year=` request returns nothing), the etiquette (1 request/s, facilities we hold, once a year when CARB publishes), and that the report prefix changes each release (hence `discover_report`). Leading-dot fix: one `re.sub` over `"(?:[^"\\]|\\.)*"|(?<![\w.])(-?)\.(\d)` returning string matches unchanged.
- [ ] **Step 4: Run** the same — expect PASS.
- [ ] **Step 5: Commit** `feat(emissions): client for CARB's pollution map facility endpoint`.

---

### Task 3: `import_pollution_map` command

**Files:**
- Create: `camp/apps/emissions/management/commands/import_pollution_map.py`
- Modify: `camp/apps/emissions/importers/pollution_map.py` (`year_agreement`)
- Test: `camp/apps/emissions/tests/test_pollution_map.py` (`ImportCommandTests`)

**Interfaces:**
- Consumes: Task 1 fields; Task 2 everything; `stats.weighted_lbs(weight_field)`, `stats.clear_caches()`; `SourceImport`.
- Produces:
  - `pollution_map.year_agreement(year: int) -> dict[str, tuple[float | None, int]]`: keys `'cancer'`, `'chronic'`, `'acute'`; CARB = `{facility_id: carb_<x>_score}` from the year's records, ours = per-facility `Sum(weighted_lbs('<x>_weight'))` over the year's `ToxicEmission` rows with `pollutant__kind=TOXIC`; through `rank_agreement`.
  - Options: `--pause` (float, default 1.0), `--refresh` (refetch facilities already fetched for this report), `--limit N`, `--facility SQID` (repeatable; implies those facilities whether or not fetched).
  - One `SourceImport(source=SOURCE, version=<report>, notes={...})` per finished run, notes keys: `report`, `fetched`, `not_found`, `failed`, `no_basin`, `records_set`, `unmatched_years`, `pm_mismatch`, `remaining`, `agreement` (`{'year': Y, 'cancer': [rho, n], 'chronic': [...], 'acute': [...]}` for the newest year with any stored score, or `{}`).

Behavior:
- Report: GET `MAP_URL` (HEADERS, timeout 60); `discover_report`; on a request error or None, print `WARNING: ... using pinned a24_cei_facems_geoid` and use `PINNED_REPORT`; when discovered differs from the pinned one, print a note to update `PINNED_REPORT`.
- Facilities: `Facility.objects.order_by('pk')`; without `--refresh`/`--facility`, `exclude(pollution_map_report=report)`; then `--limit`.
- Per facility: wait until `pause` seconds since the previous request started (`time.monotonic`, `time.sleep`); `fetch_facility`. A `ReportError` before any facility succeeded this run → `CommandError` (nothing written); after → counted `failed`. `FetchError` → `failed`, facility not marked. 10 failures in a row → `CommandError('... 10 failures in a row; re-run to resume')`. Header-only → `not_found` (still marked, its values cleared).
- Apply, in one `transaction.atomic()` per facility: rows whose (CO, DIS, FACID) isn't the facility's are ignored; for each of the facility's records, set `pm25`/`carb_*_score` from the row for its year, or None when no row; `bulk_update`; count rows from the first year we hold (`EmissionsRecord` min year, read once) on with no record as `unmatched_years`; count `pm_mismatch` where stored `pm` and the row's `PMT` differ by more than 1% of the larger; set `facility.pollution_map_report = report` (`update_fields`).
- End: `year_agreement` for the newest year with stored scores, stamp, `stats.clear_caches()`. Output (`self.stdout.write`, like `import_ceidars`): `a24_cei_facems_geoid: 20 facilities fetched (1 not at CARB, 0 failed, 0 without an air basin), 118 records set, 3 years without a record, 0 PM mismatches; 9,906 left` then `2024 rank agreement with CARB: cancer 0.84 over 512, chronic 0.79 over 300, acute 0.61 over 120` (`n/a` for a None figure).

- [ ] **Step 1: Write the failing tests.** In `setUp`, patch `pollution_map.requests.get` with a fake answering `MAP_URL` with `INDEX` and each facility URL with a body built from the fixture facilities' real keys: TEST PLANT (`10_SJV_SJU_1`) 2024 `PM2_5T .9` with scores, 2023 `PM2_5T .7`, 2019 (no record, but before the fixture's first year 2023: not counted); TEST CEMENT (`15_MD_KER_2`) 2024 `15.0` and 2023 (it has no 2023 record: the one counted unmatched year); TEST GAS STATION (`15_SJV_SJU_2`) header only (`fetched` counts it; `not_found` too). Patch `pollution_map.time.sleep`. Call with `pause=0` unless the test is about the pause.

```python
def test_sets_pm25_and_scores_and_stamps(self):
    call_command('import_pollution_map', pause=0, stdout=StringIO())
    record = EmissionsRecord.objects.get(facility_id=1, year=2024)
    assert record.pm25 == Decimal('0.9') and record.carb_cancer_score is not None
    assert EmissionsRecord.objects.get(facility_id=1, year=2023).pm25 == Decimal('0.7')
    notes = SourceImport.objects.get(source=pollution_map.SOURCE).notes
    assert (notes['report'], notes['fetched'], notes['not_found'], notes['unmatched_years']) == ('a24_cei_facems_geoid', 3, 1, 1)
    assert set(Facility.objects.values_list('pollution_map_report', flat=True)) == {'a24_cei_facems_geoid'}

def test_never_creates(self):
    before = (Facility.objects.count(), EmissionsRecord.objects.count())
    call_command('import_pollution_map', pause=0, stdout=StringIO())
    assert (Facility.objects.count(), EmissionsRecord.objects.count()) == before

def test_resume_skips_fetched_facilities(self):
    call_command('import_pollution_map', pause=0, limit=1, stdout=StringIO())
    call_command('import_pollution_map', pause=0, stdout=StringIO())
    assert self.facility_requests() == ['10_SJV_SJU_1', '15_SJV_SJU_2', '15_MD_KER_2']  # each once, in pk order

def test_refresh_clears_years_carb_dropped(self):
    call_command('import_pollution_map', pause=0, stdout=StringIO())
    self.bodies['10_SJV_SJU_1'] = self.body_without_year('10_SJV_SJU_1', 2024)
    call_command('import_pollution_map', pause=0, refresh=True, stdout=StringIO())
    record = EmissionsRecord.objects.get(facility_id=1, year=2024)
    assert record.pm25 is None and record.carb_cancer_score is None

def test_failed_facility_is_not_marked(self):
    self.statuses['15_SJV_SJU_2'] = 500
    call_command('import_pollution_map', pause=0, stdout=StringIO())
    assert Facility.objects.get(pk=2).pollution_map_report == ''
    assert SourceImport.objects.get(source=pollution_map.SOURCE).notes['failed'] == 1

def test_broken_report_is_a_command_error(self):
    self.bodies = {key: '([\n]\n]);' for key in self.bodies}
    with pytest.raises(CommandError):
        call_command('import_pollution_map', pause=0, stdout=StringIO())
    assert not Facility.objects.exclude(pollution_map_report='').exists()

def test_stops_after_consecutive_failures(self):
    # 12 facilities whose requests all fail (factory-made copies of TEST PLANT with new facids)
    with pytest.raises(CommandError, match='10 failures in a row'):
        call_command('import_pollution_map', pause=0, stdout=StringIO())

def test_pinned_report_when_the_page_has_none(self):
    self.index = '<html>// rpt=a24_cei_facems_geoid</html>'
    out = StringIO()
    call_command('import_pollution_map', pause=0, stdout=out)
    assert 'pinned' in out.getvalue() and 'rpt=a24_cei_facems_geoid' in self.requested_urls()[-1]

def test_facility_option_and_pause(self):
    plant = Facility.objects.get(pk=1)
    with patch.object(pollution_map.time, 'monotonic', side_effect=[0.0, 0.2, 0.2, 1.0, 1.0]):
        call_command('import_pollution_map', facility=[plant.sqid, plant.sqid], pause=1.0, stdout=StringIO())
    assert self.facility_requests() == ['10_SJV_SJU_1']  # a facility named twice is fetched once
    assert pollution_map.time.sleep.call_args_list == [] or all(c.args[0] <= 1.0 for c in pollution_map.time.sleep.call_args_list)

def test_rank_agreement_from_stored_scores(self):
    call_command('import_pollution_map', pause=0, stdout=StringIO())
    agreement = SourceImport.objects.get(source=pollution_map.SOURCE).notes['agreement']
    assert agreement['year'] == 2024 and {'cancer', 'chronic', 'acute'} <= agreement.keys()

def test_bumps_the_cache_generation(self):
    before = stats.generation()
    call_command('import_pollution_map', pause=0, stdout=StringIO())
    assert stats.generation() == before + 1
```
(The helpers `facility_requests()`, `requested_urls()`, `body_without_year()`, and the `bodies`/`statuses`/`index` dicts belong to the test class's fake; the implementer writes them. `test_facility_option_and_pause` may be simplified to asserting one request and that `sleep` is never called with more than `pause`; it must not make the suite wait.)

- [ ] **Step 2: Run** `TEST camp/apps/emissions/tests/test_pollution_map.py` — expect FAIL (Unknown command).
- [ ] **Step 3: Implement** the command and `year_agreement` as above.
- [ ] **Step 4: Run** the same — expect PASS.
- [ ] **Step 5: Commit** `feat(emissions): import facility PM2.5 from CARB's pollution map`.

---

### Task 4: PM2.5 as the default

**Files:**
- Modify: `camp/apps/emissions/pollutants.py` (`DEFAULT_CRITERIA = 'pm25'`), `fixtures/emissions.yaml` (2024 records: TEST PLANT `pm25: "0.9"`, TEST CEMENT `pm25: "15.0"`)
- Test: `camp/apps/emissions/tests/test_stats.py`, `test_views.py`; every emissions/API test that relied on NOx being the default gets an explicit `pollutant='nox'` (or `?pollutant=nox`), its assertions unchanged.

- [ ] **Step 1: Write the failing tests**

```python
# test_stats.py
def test_defaults(self):  # updated
    assert scope().pollutant.key == 'pm25'

def test_pm25_totals(self):
    assert round(float(stats.totals(scope(year=2024, pollutant='pm25'))['pm25']), 6) == 15.9

def test_null_pm25_is_unreported(self):
    # TEST GAS STATION's 2024 record has pm25 null: it must not rank as 0
    ranks = stats.facility_ranks(Facility.objects.get(pk=2), 2024)
    assert 'pm25' not in [rank['pollutant'].key for rank in ranks]  # adapt to facility_ranks' real return shape

# test_views.py
def test_home_defaults_to_pm25(self):
    response = self.client.get(reverse('emissions:home'))
    assert response.context['scope'].pollutant.key == 'pm25'  # adapt to the context name ScopeMixin uses
```

- [ ] **Step 2: Run** `TEST camp/apps/emissions/tests/test_stats.py camp/apps/emissions/tests/test_views.py` — expect FAIL on the new tests.
- [ ] **Step 3: Implement**: flip the default, add the fixture values.
- [ ] **Step 4: Run** `TEST camp/apps/emissions camp/api/v2/emissions camp/api/v2/meta -n 4 --dist loadscope` — expect PASS after adding explicit `pollutant='nox'` where tests assumed the default.
- [ ] **Step 5: Commit** (changed files by name) `feat(emissions): default the explorer to PM2.5`.

---

### Task 5: Import audit steps

**Files:**
- Modify: `camp/apps/emissions/audit.py`
- Test: `camp/apps/emissions/tests/test_audit.py`

**Interfaces:**
- Consumes: Task 1 fields; Task 3 `pollution_map.SOURCE`, the stamp's `report`, `pollution_map.year_agreement`.
- Produces: `RANK_AGREEMENT_FLOOR = 0.7`, `RANK_AGREEMENT_MIN_PAIRS = 10`; `pollution_map() -> Step` (command `import_pollution_map`: found `{done:,}/{total:,} facilities fetched for {report}; {_stamped(stamp)}`; MISSING with fix `python manage.py import_pollution_map` when no facility is marked; PARTIAL with note `{n:,} facilities left; re-run to resume` when some aren't marked with the newest stamp's report; else OK); `pollution_map_year(year) -> Step` (command `f'  PM2.5 {year}'`, `_county_step` over the year's records with `pm25` not null, noun `records with PM2.5`, fix `python manage.py import_pollution_map`; a note `rank agreement with CARB: cancer 0.84 over 512, chronic ..., acute ...` from `year_agreement(year)`; PARTIAL with note `CARB's CANC_SCORE ranks facilities unlike our cancer weights (0.42 < 0.7): check ToxicPollutant.set_weights` (CHRON_SCORE/chronic, ACUTE_SCORE/acute likewise) when a figure with at least `RANK_AGREEMENT_MIN_PAIRS` pairs is under the floor; MISSING stays MISSING). In `audit()`: after `facility_points()`, `pollution_map()` then `pollution_map_year(year)` for `CEIDARS_YEARS` newest first, then `icis_air()`. Update the docstring's step list.

- [ ] **Step 1: Write the failing tests**

```python
def test_pollution_map_partial_until_every_facility_is_fetched(self):
    SourceImport.objects.create(source='pollution-map', version='a24_cei_facems_geoid', notes={'report': 'a24_cei_facems_geoid'})
    Facility.objects.filter(pk=1).update(pollution_map_report='a24_cei_facems_geoid')
    step = self.steps()['import_pollution_map']
    assert step.status == audit.PARTIAL and any('2 facilities left' in note for note in step.notes)

def test_pollution_map_year_reports_rank_agreement(self):
    EmissionsRecord.objects.filter(year=2024).update(pm25=1)
    with patch.object(pollution_map, 'year_agreement', return_value={'cancer': (0.84, 512), 'chronic': (0.79, 300), 'acute': (0.61, 5)}):
        step = self.steps()['  PM2.5 2024']
    assert any('cancer 0.84 over 512' in note for note in step.notes)
    assert step.status != audit.PARTIAL or not any('ACUTE_SCORE' in note for note in step.notes)  # 5 pairs: no verdict

def test_low_rank_agreement_is_partial(self):
    EmissionsRecord.objects.filter(year=2024).update(pm25=1)
    with patch.object(pollution_map, 'year_agreement', return_value={'cancer': (0.42, 512), 'chronic': (0.9, 300), 'acute': (None, 0)}):
        step = self.steps()['  PM2.5 2024']
    assert step.status == audit.PARTIAL and any('0.42 < 0.7' in note for note in step.notes)

def test_pollution_map_comes_after_the_point_cleanup(self):
    commands = [step.command for step in audit.audit()]
    assert commands.index('clean_facility_points') < commands.index('import_pollution_map') < commands.index('  PM2.5 2024') < commands.index('import_icis_air')
```
(The fixture's counties make `_county_step` PARTIAL for coverage; assert on notes as above, not on OK.)

- [ ] **Step 2: Run** `TEST camp/apps/emissions/tests/test_audit.py` — expect FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the same — expect PASS (the existing order test included).
- [ ] **Step 5: Commit** `feat(emissions): audit the pollution map import and CARB rank agreement`.

---

### Task 6: About copy

**Files:**
- Modify: `camp/templates/emissions/about.html` (pollutant table; the paragraph at line 134)
- Test: `camp/apps/emissions/tests/test_views.py`

Exact copy:
- New first table row: `<tr><td><strong>PM2.5</strong></td><td>Fine particles 2.5 microns across and smaller; CARB's estimate for each facility, from its total PM</td><td>tons/year</td></tr>`
- Replace line 134 with: `<p>Facilities report total PM, not PM2.5. The explorer's PM2.5 is CARB's estimate from its Pollution Mapping Tool, which splits each facility's total PM by the particle sizes typical of its kinds of sources.</p>`

- [ ] **Step 1: Write the failing test**

```python
def test_about_explains_pm25(self):
    html = self.client.get(reverse('emissions:about')).content.decode()
    assert "CARB's estimate for each facility, from its total PM" in html
    assert "doesn't report PM2.5 by facility" not in html
```

- [ ] **Step 2: Run** `TEST camp/apps/emissions/tests/test_views.py -k about` — expect FAIL.
- [ ] **Step 3: Edit the template.**
- [ ] **Step 4: Run** the same — expect PASS.
- [ ] **Step 5: Commit** `docs(emissions): explain CARB's facility PM2.5 on the About page`.

---

### Task 7: Acute-weighted toxics in the picker

`ToxicPollutant.acute_weight` is already computed by `set_weights()` from OEHHA's acute REL; nothing offers it yet. (Rank agreement already covers acute from Tasks 2, 3 and 5.)

**Files:**
- Modify: `camp/apps/emissions/pollutants.py` (WEIGHTED, the module docstring's "two weighted" wording), `camp/templates/emissions/includes/scope-picker.html:94` (divider after `acute`), `camp/templates/emissions/about.html` (one sentence on the acute measure beside the chronic one), anything that branches on the weighted pair (grep `chronic` in `camp/apps/emissions` and `camp/templates/emissions`, excluding tests)
- Test: `camp/apps/emissions/tests/test_stats.py`, `test_views.py`; `camp/api/v2/meta/tests/catalog_snapshot.json` if the catalog lists weighted measures

**Interfaces:**
- Produces: `pollutants.ACUTE = Pollutant('acute', 'Acute-weighted', 'Acute hazard-weighted toxics (relative)', toxic=True, weight_field='acute_weight')`, after `CHRONIC` in `WEIGHTED`.

- [ ] **Step 1: Write failing tests**: `POLLUTANTS['acute'].weight_field == 'acute_weight'` and `.unit == 'share'`; mirror the existing chronic share test with `acute_weight` (a facility whose one toxic has `acute_weight > 0` gets a non-null acute share); the home page renders an `acute` option after `chronic` and the divider follows `acute`, not `chronic`; the About page mentions the acute measure.
- [ ] **Step 2: Run** `TEST camp/apps/emissions/tests/ -k acute` — expect FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `TEST camp/apps/emissions camp/api/v2/emissions camp/api/v2/meta -n 4 --dist loadscope` — expect PASS; then makemigrations `--check --dry-run` (`No changes detected`).
- [ ] **Step 5: Commit** (files by name) `feat(emissions): acute-weighted toxics measure`.

## PR description notes (deploy)

Drafted by the controller after the smoke run, with the measured per-facility time and the full-crawl estimate: deploy (migration `emissions.0002_pm25`: four nullable columns on `EmissionsRecord`, one blank-default column on `Facility`), then the crawl (a long one-off; Derek decides between a detached one-off dyno and a local run against prod), then `audit_emissions_imports`. Until the crawl runs, PM2.5 (the default) shows facilities as unreported.
