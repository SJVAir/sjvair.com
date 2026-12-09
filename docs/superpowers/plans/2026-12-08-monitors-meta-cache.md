# monitors/meta/ cache Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Serve `GET /api/2.0/monitors/meta/` from the server cache (0 SQL on a hit, 1 on a miss) with
`Cache-Control: public, max-age=3600`, the body byte-for-byte unchanged.

**Architecture:** `MonitorMetaEndpoint` gains `CachedEndpointMixin` (24 h, encoded body). Its key ignores
the query string and carries the host, the deploy's commit, `DEFAULT_POLLUTANT` and a
`DefaultCalibration` version kept in the cache, which `post_save`/`post_delete` receivers replace.
`DefaultCalibration` is read once per miss.

**Tech Stack:** Django 5.2, django-resticus, Django cache (memcached in production, locmem in tests).

**Spec:** `docs/superpowers/specs/2026-12-08-monitors-meta-cache-design.md`

## Global Constraints

- The response body is byte-for-byte today's, on a miss and on a hit. Only headers change.
- Server cache 86400 s, `cache_key_version = 1`; browser `Cache-Control: public, max-age=3600` on every 200.
- A host's `school_guidelines.source.url` is only ever served to that host.
- Saving or deleting a `DefaultCalibration` (admin, ORM, `loaddata`) makes the next request a miss.
- No migration. No change to any other endpoint's output.
- Tests: `django.test.TestCase`, plain `assert`.

**Test command** (from the worktree; `.env.test` is already copied there; one harmless
"fatal: not a git repository" line is expected):

```bash
podman run --rm --network sjvaircom_sjvair-net --env-file .env.test -e BAM_MIRROR_ENABLED=0 \
  -e TWILIO_AUTH_TOKEN=test-token -v "$PWD":/app:z -w /app sjvair-com-test:latest \
  pytest <path> -v
```

Below, "Run: `T <path>`" means this command with `<path>`.

## Review Focus

1. A query string (`?foo=1`, a cache-buster) must not create a new entry or change the body: pinned in Task 2 (`test_query_string_shares_entry`).
2. Two hosts (`www.sjvair.com`, `localhost:5173`) never see each other's guidelines URL: Task 2 (`test_hosts_get_their_own_url`).
3. A blank `calibration` row still falls back to the default stage's first processor in one query: Task 1 (`test_blank_row_falls_back`).
4. A cache that lost the version key (restart, eviction) yields a miss, never an error: Task 1 (`test_missing_version_starts_new`).
5. Tests that roll back fixture rows (no signals) must not see another test's cached meta: Task 2 conftest fixture.

---

### Task 0: Byte pin from the base code (scratch, not committed)

**Files:**
- Create: `/tmp/claude-1000/s/851728279350/scratchpad/meta_pin.py` (a test module run by mounting it into the container)

- [ ] **Step 1:** Write a `TestCase` with `fixtures = ['default-calibrations.yaml']` that GETs `reverse('api:v2:monitors:monitor-meta')` with `django.test.Client` for hosts `testserver`, `www.sjvair.com` and `localhost:5173` (`HTTP_HOST=`), joins the body (`b''.join(r.streaming_content)` if streaming, else `r.content`) and, when env `PIN_WRITE=1`, writes `/pin/<host>.json`; otherwise asserts equality with those files. Use `override_settings(ALLOWED_HOSTS=['*'], DEFAULT_POLLUTANT='pm25')`.
- [ ] **Step 2:** Run it on the base code (before Task 1) with `-e PIN_WRITE=1 -v <scratch>/pin:/pin:z -v <scratch>/meta_pin.py:/app/camp/api/v2/monitors/tests/test_zz_pin.py:z`. Expected: 3 files written.
- [ ] **Step 3:** Run again without `PIN_WRITE`. Expected: PASS. Then change one value in a pin file by hand: FAIL. Restore it.
- [ ] Re-run after Tasks 2 and 3 (twice in one test each: miss, then hit). Expected: PASS both times.

### Task 1: One `DefaultCalibration` read, and its cache version

**Files:**
- Modify: `camp/apps/calibrations/utils.py` (split the fallback out of `get_default_calibration`)
- Create: `camp/apps/calibrations/signals.py`
- Modify: `camp/apps/calibrations/apps.py` (`ready()` imports `signals`)
- Modify: `camp/api/v2/monitors/endpoints.py` (`MonitorMetaEndpoint.get`, `get_monitors`)
- Test: `camp/apps/calibrations/tests/test_defaults_version.py`, `camp/api/v2/monitors/tests/test_meta_cache.py`

**Interfaces:**
- Produces: `resolve_default_calibration(monitor_model, entry_model, stored: str | None) -> str` in `calibrations/utils.py` (stored row value, `None` when there's no row; blank or `None` falls back as today). `get_default_calibration` calls it.
- Produces: `DEFAULTS_VERSION_KEY = 'calibrations:defaults-version'`, `defaults_version() -> str` (cache value; when missing, `cache.add` a new `uuid4().hex` with timeout `None` and return what's stored), `bump_defaults_version() -> None` (`cache.set` a new uuid, timeout `None`), in `calibrations/signals.py`, with `post_save` and `post_delete` receivers on `DefaultCalibration` calling `bump_defaults_version`.
- `MonitorMetaEndpoint.get` reads `DefaultCalibration.objects.values_list('monitor_type', 'entry_type', 'calibration')` once into `stored: dict[(monitor_type, entry_type), str]`; `published = set(stored)`; `available_pollutants(published)` as now; `get_monitors(published, stored)` uses `resolve_default_calibration(monitor_model, entry_model, stored.get(pair))`.

- [ ] **Step 1: Failing tests**
  - `test_bump_changes_version`: `v = defaults_version(); bump_defaults_version(); assert defaults_version() != v`.
  - `test_missing_version_starts_new`: `cache.delete(DEFAULTS_VERSION_KEY); v = defaults_version(); assert v and defaults_version() == v`.
  - `test_save_and_delete_bump`: create, then update, then delete a `DefaultCalibration`; the version differs after each.
  - `test_blank_row_falls_back` (no fixtures; a `DefaultCalibration(monitor_type='purpleair', entry_type='pm25', calibration='')`): `resolve_default_calibration(PurpleAir, PM25, '') == get_default_calibration(PurpleAir, PM25)` and equals `PurpleAir.ENTRY_CONFIG[PM25]['processors'][PurpleAir.get_default_stage(PM25)][0].name`; `resolve_default_calibration(PurpleAir, PM25, None)` the same.
  - `test_meta_miss_runs_one_query` (fixture `default-calibrations.yaml`, cache cleared): `with self.assertNumQueries(1):` GET meta with `Client`.
- [ ] **Step 2:** Run: `T camp/apps/calibrations/tests/test_defaults_version.py camp/api/v2/monitors/tests/test_meta_cache.py`. Expected: FAIL (import errors; ~36 queries).
- [ ] **Step 3:** Implement the interfaces above.
- [ ] **Step 4:** Run the same, plus `T camp/api/v2/monitors/tests camp/apps/calibrations camp/api/v2/meta`. Expected: PASS. Run the Task 0 pin: PASS.
- [ ] **Step 5:** Commit `perf(monitors): read DefaultCalibration once for monitors/meta/; add its cache version` (stage by path).

### Task 2: Server cache, browser header

**Files:**
- Modify: `camp/api/v2/monitors/endpoints.py` (`MonitorMetaEndpoint`)
- Modify: `conftest.py` (autouse fixture calling `bump_defaults_version()` before each test: fixture rows rolled back by `TestCase` send no signal)
- Test: `camp/api/v2/monitors/tests/test_meta_cache.py`

**Interfaces:**
- Consumes: `defaults_version()` (Task 1), `settings.COMMIT_HASH`, `settings.DEFAULT_POLLUTANT`.
- `class MonitorMetaEndpoint(CachedEndpointMixin, Endpoint)`: `cache_timeout = 86400`, `cache_key_version = 1`, `cache_encoded = True`, `cache_refresh = False`.
- `get_cache_key_params(self) -> dict`: ignores the request's query string; returns `{'host': self.request.get_host(), 'defaults': defaults_version(), 'release': settings.COMMIT_HASH or '', 'pollutant': settings.DEFAULT_POLLUTANT}`. (`_cc`/`_warm` still work: the mixin reads them from `request.GET` directly.)
- `get()` calls `super().get(...)` and, when `status_code == 200`, sets `response['Cache-Control'] = 'public, max-age=3600'`, with a comment: browsers may show a `DefaultCalibration` edit up to an hour late, accepted because thousands of widget clients load this endpoint and edits are rare (the server entry clears on save). The current body builder moves to a method the mixin's `super().get()` reaches (the mixin calls `super().get`, so keep the builder as `Endpoint.get`'s override below the mixin, e.g. a private base class or `build_payload` called from it).

- [ ] **Step 1: Failing tests** (fixture `default-calibrations.yaml`, `override_settings(ALLOWED_HOSTS=['*'])`, `Client`):
  - `test_hit_runs_no_queries`: first GET `X-Cache-Status == 'MISS'`; second inside `assertNumQueries(0)`, `X-Cache-Status == 'HIT'`, same bytes.
  - `test_cache_control_on_miss_and_hit`: both `== 'public, max-age=3600'`.
  - `test_query_string_shares_entry`: GET `meta/`, then `meta/?foo=1` is `HIT` with the same bytes.
  - `test_hosts_get_their_own_url`: GET with `HTTP_HOST='www.sjvair.com'` then `'localhost:5173'`; the second is `MISS`; each `data.entries.pm25.school_guidelines.source.url` starts with `http://<its host>/`.
  - `test_save_invalidates`: GET; change the purpleair/pm25 row's `calibration` and `.save()`; next GET is `MISS` and its `monitors.purpleair.entries.pm25.default_calibration` is the new value; `.delete()` it, next GET `MISS` with `published` false for that pair.
  - `test_new_release_misses`: GET; `override_settings(COMMIT_HASH='abc')` GET is `MISS`.
- [ ] **Step 2:** Run: `T camp/api/v2/monitors/tests/test_meta_cache.py`. Expected: FAIL (no `X-Cache-Status`, no `Cache-Control`).
- [ ] **Step 3:** Implement the interfaces above and the conftest fixture.
- [ ] **Step 4:** Run: `T camp/api/v2/monitors/tests camp/apps/calibrations camp/api/v2/meta`. Expected: PASS. Task 0 pin, miss then hit: PASS. Then restore the base `endpoints.py` (`git show origin/main:camp/api/v2/monitors/endpoints.py > camp/api/v2/monitors/endpoints.py`), run the pin: PASS (proves the pin compares the right thing); `git checkout camp/api/v2/monitors/endpoints.py`.
- [ ] **Step 5:** Commit `perf(monitors): cache monitors/meta/ for 24 h per host, public max-age=3600`.

### Task 3: Documentation, full suite, measurement

**Files:**
- Modify: `CLAUDE.md` (`## Metadata Endpoints`: a bullet after the `monitors/meta/` text in "Domain meta endpoints")
- Modify: the spec (the key also carries `COMMIT_HASH` and `DEFAULT_POLLUTANT`; the query string is ignored)

- [ ] **Step 1:** CLAUDE.md bullet, **monitors/meta/ cache**: cached server-side 24 h (`cache_encoded`, `cache_key_version` 1), keyed by host (the guidelines URL is absolute), `COMMIT_HASH` (each deploy starts fresh), `DEFAULT_POLLUTANT` and the `DefaultCalibration` version (`calibrations/signals.py`: any save or delete, `loaddata` included, retires every host's entry; `QuerySet.update()` and raw SQL don't, so they wait out the 24 h or need `?_cc=1` per host). The query string is ignored. 200s are `public, max-age=3600`: **browsers can show a `DefaultCalibration` edit up to an hour late**, accepted (2026-12-08) because thousands of widget clients load this on every page view and the edits are rare.
- [ ] **Step 2:** Full suite: `T` with `-n 4 --dist loadscope` (no path). Expected: all pass. Save output with `tee` to the scratchpad.
- [ ] **Step 3:** Measure on the local stack outside :40–:50: a throwaway `sjvaircom_web:latest` container with the worktree mounted and `--env-file ../../.env`, `manage.py shell -c "exec(open(...).read())"` running a script that GETs meta through `django.test.Client` (`HTTP_HOST='localhost:8000'`) with `CaptureQueriesContext`: base code vs. branch, cold (`?_cc=1`) and cached, median of 20 each: queries, ms, bytes. Record the table for the PR.
- [ ] **Step 4:** Commit `docs: monitors/meta/ cache and its hour's browser delay`.
