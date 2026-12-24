# Deferred work

sjvair.com's register of work that was deferred on purpose. Add an entry in the same change that defers
something. Each entry has a date, why it was deferred, and what should trigger revisiting it.
Entries leave only by being done, or dropped by the user (moved to "Dropped", with the reason).
Search this file for due triggers before starting work.

This repo is public: security details go to the coordinator, never here.

Entries up to 2026-12-14 were kept in data-dashboard's `DEFERRED.md` and moved here on 2026-12-23, each
re-checked against the code that day. "Spec" and "step" numbers in them are the dashboard project's.

**Due a decision** (the trigger has passed): "App-wide Postgres JIT off" and "Should hidden monitors be
subscribable and send alert texts?".

## Ask the user first

- **Ask the user before changing the API's cross-origin settings.** _Noted 2026-09-24._ The coordinator
  has the details. **Revisit when** a change to those settings comes up.

- **Ask the user before changing the unfiltered regions list.** _Noted 2026-12-14._ The coordinator has
  the details. **Revisit with** the next change to the regions endpoints.

- **Ask the user before changing `CachedEndpointMixin`'s control parameters.** _Deferred 2026-12-09 (the
  user, #362 review)._ The coordinator has the details. The mixin changed on 2026-12-23
  (its key counts every value of a repeated query parameter); the control parameters weren't touched.
  **Revisit when** the mixin next changes.

## Platform and settings

- **Pinning django-resticus.** _Deferred 2026-09-28 by the user, who is discussing it with resticus's
  developer._ `requirements/base.txt` installs its `develop` branch unpinned. **Revisit after** that
  conversation.

- **App-wide Postgres JIT off, or fixing the queries that trip it.** _Deferred
  2026-11-10 (the user, closest-monitor work)._ Option: `-c jit=off` in `DATABASES` `OPTIONS`
  (`camp/settings/test.py` already sets it for tests), or rewriting the queries whose planner cost
  crosses `jit_above_cost`. Deferred because it affects every query, summary rollups included, so
  it needs its own measurement; the closest fix doesn't need it (its rewritten query costs about
  16k, below the 100k threshold). Related: switching `get_active()` itself from the join and
  `DISTINCT` to `EXISTS`, which may have the same cost in its other callers (the list,
  `current/`, `at/`, alerts); that needs a caller list and tests pinning each caller's rows.
  A likely candidate (sjvair.com #327's measurements, 2026-11-10): `pm25/current/` cache misses still
  take about 950 ms with 4 queries locally, probably the same join plus `filter_healthy`; it's
  prewarmed, so most readers hit the cache. Its join was replaced in `CurrentData` by #328
  (2026-11-10), but JIT still fires on the new `current/` plans for about 25–50 ms (cost
  320k–410k), so this entry still covers it.
  **Revisit when** the post-deploy check shows production has JIT on, or another endpoint's
  `EXPLAIN` shows JIT time dominating. **Due now:** the check on 2026-12-12 found JIT on in
  production.

- **resticus streams JSON one token at a time (django-resticus).** _Deferred 2026-11-10 (the
  user, sjvair.com monitor-list work)._ `StreamingJSONResponse` (`resticus/http.py`) passes
  `JSON_ENCODER().iterencode(data)` straight to `StreamingHttpResponse`, so the 486 KB monitor
  list goes out as about 87,000 pieces; the per-piece cost in Django's streaming path and
  `GZipMiddleware` is about 160 ms of a 170 ms cache hit locally. Fix in resticus: group the
  pieces into chunks of about 64 KB. Deferred because it's a change to the resticus fork (a
  separate repo; sjvair.com installs `develop` unpinned, and the local stack mounts the
  `go-live` branch); sjvair.com's follow-up PR (`select_related('airgradient__place')` in
  `MonitorMixin`, and `CachedEndpointMixin` caching encoded bytes, opt-in for `MonitorList` and
  `CurrentData`) sidesteps it for those two endpoints. **Revisit when** another large streaming
  endpoint (such as entries JSON lists) shows slow body time, or at the next resticus release
  work.

- **Test settings still take `BAM_MIRROR_ENABLED` from the local env.** _Noted 2026-10-19; half done by
  2026-12-14._ `camp/settings/test.py` now pins a dummy Twilio token, but with `BAM_MIRROR_ENABLED=1` in
  the local `.env.test`, 2 BAM tests fail (they expect it off, the default). **Why deferred:** passing
  `-e BAM_MIRROR_ENABLED=0` avoids it, and CI doesn't set it. **Revisit with** the next test or settings
  change: pin `BAM_MIRROR_ENABLED = False` there.

- **`ensure_csrf_cookie` on the map page.** _Deferred 2026-10-21 (monitor-map
  SDK 4.7 design)._ The subscribe button's `X-CSRFToken` relies on the `csrftoken` cookie
  that Django sets at login (1-year cookie vs. a 2-week session), so the page doesn't set it
  itself. **Revisit if** the resticus rollout's end-to-end subscribe check finds the cookie
  missing, or sjvair.com changes its CSRF/session settings. Needs a sjvair.com plan.
  **Checked 2026-10-22:** the signed-in check on local sjvair.com found the cookie present,
  so it stays deferred.

- **Prewarm the weather `current/` URLs.** _Deferred 2026-12-14 (weather stations layer,
  sjvair.com PR #368)._ `cache_refresh_qs` is one query string for all of `CurrentData`'s
  `cache_refresh_kwargs`, so warming `?dataset=weather` too needs `CachedEndpointMixin` to take a list
  of query-string sets, a change to every cached endpoint (the explorers included), for a cold compute
  of about 40 stations at most once per reading per 90 s. **Why deferred:** the cost of the change
  outweighs an occasional cold miss. **Revisit when** weather `current/` misses show up as slow in the
  logs, or more opt-in datasets get map layers.

- **Leftovers from the `/workspace/` hosting review.** _Deferred 2026-10-26 (#295's final review)._
  - `seed_beta_tester` (local only) removes staff and superuser rights and resets the password when its
    identifier belongs to an existing account, and fails with an `IntegrityError` on a second email
    identifier (its placeholder phone number is unique).
  - A newline in the path skips the `/workspace/` route (its pattern has no DOTALL).
  - The manifest is cached for the life of the process, so a new dashboard import needs a restart in
    development; a missing one logs an error on every fetch.
  - `X-Frame-Options: DENY` comes from the global default, not the view. A test covers it.

  **Why deferred:** minor, and mostly local. **Revisit when** someone next touches `camp/apps/workspace`.

## API

- **Invalid filter values are silently ignored.** _Noted 2026-10 (the server follow-ups)._ A value that
  doesn't parse is dropped rather than answered with a 400, so a bad `timestamp__gte` can return a
  monitor's whole history. **Why deferred:** a fix changes every filtered endpoint. **Revisit when** the
  user picks it up; it needs its own approved plan.

- **API v2 archive links point at v1.** _Noted 2026-10-19 (Alerts fix)._ The
  v2 monthly-archive list builds each file's `url` with `Archive.get_csv_url()`, which
  reverses the **v1** route (`/api/1.0/.../archive/<year>/<month>/`), and the v2 archive
  tests (`camp/api/v2/archive/tests.py`) also exercise the v1 routes, so the v2 endpoints
  are untested. No current client uses archives (the SDK wraps them). **Revisit when**
  anything starts using monthly archives (e.g. a dashboard download feature), or with the
  next sjvair.com API cleanup. Needs an approved sjvair.com plan.

- **A bulk summary request with two errors reports only the date error.** _Deferred
  2026-11-15 (sjvair.com #334, sjvair-com-8a)._ A request with neither `region` nor `type` and a
  bad date span gets only the date error, because `BulkSummaryDateRangeForm.clean` raises instead
  of calling `add_error` (the monitor bulk form shares it). It's a 400 either way. **Revisit
  when** the bulk date form is next touched, or if a client needs every error at once.

- **A server test for the lone empty `?date=` on the HMS lists.** _Deferred 2026-11-04 (step 3
  spec 4 final review, graded minor)._ Since sjvair.com #303, an empty `date` counts as no date
  filter, so `hms/smoke/?date=` alone now gets the today default (before, it returned every
  row). That was a deliberate call, but no test pins it. **Revisit when** someone next touches
  `camp/api/v2/hms/` (add the test to `DateRangeTestsMixin`).

- **No test for a malformed id on Smoke and Fire.** _Left from 2026-11-05._ resticus #27
  (merged 2026-11-26) makes `hms/smoke/<id>/` and `hms/fire/<id>/` answer 404 for an id that doesn't
  parse. The tests cover only an unknown id. **Revisit with** the next change to those endpoints.

- **`hms/smoke/place/` speed.** _Noted 2026-11-06 (sjvair.com #314)._ The `Smoke` date index
  (#314, migration `hms/0003`) made `hms/smoke/` list and range queries index scans (a month's
  first page: 1.6 ms → 0.07 ms on five synthetic seasons), but it didn't speed up the place
  endpoint. A county over a year still takes 1.6–1.9 s on a synthetic heavy season (2,460
  outlines; 12,300 over five seasons): the planner keeps the GiST index, and about 1.3 s is
  `ST_Union`/`ST_Intersection` on the outlines. A ZIP takes 51–67 ms. Ranges ending today
  aren't server-cached. A fix would change the query or the geometry (e.g. simplified or
  pre-clipped outlines). **Revisit when** production timings for `hms/smoke/place/` show slow
  requests, or the dashboard's smoke layer feels slow on county or larger places.

- **`regions/places/lookup/` answers are cached 24 hours.** _Deferred 2026-11-04 (summary
  cache and place lookup)._ After a boundary re-import, cached answers stay stale until they
  expire (like spec 1's place endpoints). **Revisit if** an import flow needs fresh answers:
  invalidate the keys from the import commands.

- **The Census Bureau's short name for census tracts.** _Deferred 2026-11-05 (sjvair.com region
  display names, the user)._ A tract's display name is its full code, "Census Tract
  06019000100", from the `regions/meta/` `name_template` "Census Tract {name}". The Bureau's
  own form, "Census Tract 1, Fresno County", is friendlier, but a pattern around `{name}` can't
  produce it, and the short number alone is ambiguous: 274 short tract numbers repeat across the
  eight counties locally. The server already has the parts (each tract's `metadata` holds
  `namelsad` and `countyfp`). **Revisit when** tracts show up in resident-facing views (picker
  results, starter dashboards) or users ask what a tract code means: the server would then
  send a computed name for each tract.
  **Partly answered 2026-12-15 (HPI design, the user):** HPI's views are the first resident-facing
  tract views, so the trigger fired. The user chose a friendly name ("Census Tract 1, Fresno
  County") in HPI's responses only; the general `name_template` stays. **Revisit when** tracts
  appear in other resident-facing views (picker results, starter dashboards).
  **Kept 2026-12-15 (HPI spec 3's final review, the user):** a shared Neighborhood profile's share
  notice now names its tract this way ("Your location is shared as Census Tract 06019000602, not
  your exact position."), since sharing names any swapped region by its regions name. The user
  chose to keep it. **Revisit when** tracts appear in other resident-facing views (picker results,
  starter dashboards), users ask what the code in the notice means, or the server sends a computed
  friendly name for each tract region.

- **Accent-insensitive location search.** _Deferred 2026-11-04 (sjvair.com step 3 spec 3)._
  No school or child-care name in the data has an accent today, so `ninos` vs `Niños`
  doesn't come up. **Revisit when** an import brings in accented names (Postgres `unaccent`
  is the likely fix).

- **The regions meta doesn't say which types can be simplified.** _Deferred 2026-11-15 (the dashboard's
  Map regions work)._ `regions/geojson/?simplify=1` is accepted only for county, zipcode and tract (a 400
  for any other type), and no `regions/meta/` field says so. **The dashboard asks for it:** it keeps its
  own copy of the list (`SIMPLIFIED_TYPES` in its `src/lib/widgets/map/regions.ts`). **Why deferred:** the
  list changes only when the server's does. **Revisit with** the next regions meta change: add a per-type
  `simplify` flag, and tell the coordinator so the dashboard reads it.

- **Every county on multi-county place search rows.** _Deferred 2026-11-04 (#308; the user: "option 2 might
  be the better way to go in the long run")._ `regions/places/search/` rows carry one `county`, the one
  holding the region's point-on-surface, so a region that crosses county lines shows only that one.
  Locally, by a 1%-of-area rule, that's 20 of 200 school districts, 21 of 237 ZIP codes, 5 of 56 urban
  areas and the Valley air district (8 counties). **The dashboard asks for it,** for its place picker.
  **Why deferred:** one county is enough to tell same-named results apart. **Revisit when** the picker
  labels places with their county, or users take the one county for the whole story: serve
  `counties: [...]` by the region list's `also_in` rule. Measure search time first; the per-row area math
  is the cost.

- **"No Burning For All" burn status.** _Deferred 2026-11-03 (step 3 spec 1)._ The forecast
  feed's exact `status` string for it is unconfirmed, so the `burn-status` scale has no level
  for it. The server stores unknown values as received and logs them. **Revisit when** the
  ingest log shows the new value: add the level in sjvair.com `camp/apps/forecasts/scales.py`.
  Meanwhile the Forecast strip shows the feed's text (step 4 spec 4, 2026-11-08).

- **The BAM 1022's map label stays "BAM 1022", not "SJVAir".** _Held 2026-11-12 (the user, in
  the sjvair.com monitor-meta groups session `sjvair-com-8d`)._ The user first meant to rename the
  `bam1022` type to "SJVAir" on the server. That label is the model's `verbose_name`, which also
  names the type in the admin's choices (the user wants those to stay "BAM 1022", since SJVAir may
  run other reference monitors) and is every BAM's `device` fallback in the monitor API. Why held:
  those side effects. **Fix when wanted:** a separate public label read only by
  `/api/2.0/monitors/meta/`, leaving `verbose_name` alone. **Revisit when** SJVAir branding for
  BAMs is wanted on the map or the dashboard. monitor-map 5.0 goes live showing "BAM 1022" in its
  Monitors menu where 4.3 shows "SJVAir" (the user, 2026-11-13, in monitor-map's shared-toolbar
  spec): a known difference from 4.3 for the parity review.

- **Remove the legacy subscription endpoints.** _Deferred 2026-09-28._ They remain a
  compatibility layer over alert rules, with usage logged by app version. **Revisit when**
  mobile **and** any sjvair.com pages use the new rule endpoints, **and** legacy usage
  has been near zero for a set period (e.g. 4–8 weeks), or a mobile minimum-version
  prompt guarantees nobody needs them. Removing them doesn't affect anyone's alerts.

- **Should hidden monitors be subscribable and send alert texts?** _Deferred 2026-11-08
  (sjvair.com alert current value spec)._ `is_hidden` only hides a monitor on the map. The
  subscribe endpoint accepts hidden monitors, and `periodic_alerts` evaluates and texts them
  like any other. Monitors are usually hidden for a reason, so texting from one may be wrong.
  Changing it alters SMS behaviour and raises its own questions: existing subscribers, whether
  they're told, and refusing new subscriptions. The new `monitors/<id>/alerts/current/`
  endpoint serves hidden monitors so the tile matches the texts. If hidden monitors stop being
  evaluated, it follows on its own. **Revisit before** public go-live, or when a monitor is
  first hidden on purpose while it has subscribers.

## Summaries

- **New gaps in single regions' hourly summaries go unnoticed.** _Found 2026-12-01
  (read-only, production)._ Tract weeks in mid-2026 were missing 366 to 671 region hours. The repair
  filled them, but nothing stops new ones, and `check_summary_integrity` flags only hours where every
  region is missing. Likely causes: a monitor's position or a tract's boundary added after the hour was
  written, region jobs running while monitor jobs still do, and `rebuild_summaries --monitors-only`
  without the `--regions-only` run after it. **Why deferred:** sjvair.com #357 covered only the dry
  run's noise. **Revisit with** the next change to region summaries: check whether the 2026-07-05
  Merced gap ended when a region or boundary was created.

- **Region hours missing one entry type are ignored.** _The user's call, 2026-12-01
  (sjvair.com #357)._ `--region-hours` counts an hour as missing only when it has no row of any type.
  **Revisit if** a widget shows a region hour for one pollutant and not another while the monitors
  reported both.

- **Some region hours changed from missing to weighted 0.** _Found 2026-12-01._ Between that day's
  production dry runs of `repair_summaries --region-hours` and the runs that wrote, some hours moved from
  the missing count to the weighted-0 count (under 0.3% for `mtrs`). The cause is unchecked. **Why
  deferred:** the numbers are tiny, and neither kind of hour was filled wrongly. **Revisit if** the counts
  move again in a later repair.

- **`repair_summaries --region-type` skips retired regions.** _Noted 2026-11-04._ It covers
  current regions only, so a retired one needs `--region=<pk>`. **Revisit with** the next production
  repair.

- **Old-vintage census tracts still get summaries.** _Deferred 2026-11-15 (the
  user; found while scoping spec 4's whole-type region summaries, sjvair-com-8a)._ Tracts whose
  boundary isn't `TRACT_VINTAGE` ('2020', `camp/apps/regions/querysets.py`) are "kept for
  CalEnviroScreen 4, never shown", but the region summary tasks still compute their rows (locally
  380 tracts have daily rows, 300 of them current). That's wasted work. The region list
  (`/regions/?type=tract`, all 1,161 tracts) stays as it is (the user, 2026-11-15), since the old
  tracts may serve CES4 lookups. Nothing shown uses the old rows: the whole-type scope and
  `/regions/geojson/` use `current_vintage()`. **Revisit with** the next sjvair.com change to the
  region summary tasks, or if summary task time becomes a problem.

- **Profile and speed up the nightly current-periods run.** _Deferred 2026-11-18
  (the user, session `sjvair-com-93`, sjvair.com #342)._ Profile a scoped nightly run phase by
  phase (DB reads, t-digest merge, upserts, daily-figure fill), then pick from:
  - (a) merge the month incrementally (last night's partial row plus yesterday's daily sketch,
    not up to 31 sketches); the stats stay exact, and only p25/p75 can differ slightly until
    the final rollup;
  - (b) split owners across Huey tasks, which helps only with more than one summaries worker;
  - (c) a compiled t-digest library in place of the pure-Python `tdigest` 0.5.2.2: every
    rollup gets faster, but new rows' percentiles differ slightly, and the stored-sketch
    format needs checking;
  - (d) a numpy centroid merge of our own (the server session prefers (c)).
    Local laptop timings: deploy night 34.9 s (monitors) and 62.3 s (regions); a near-steady
    night after the Nov 8–17 catch-up (540 of 568 monitor and 1,122 of 1,216 region owners
    reporting, month rolls merging up to 17 daily sketches) 49.9 s and 92.9 s. **Why deferred:** the
    user wants to go through optimizations together later, and #342 doesn't depend on it.
    **Revisit when** the user starts the optimization pass, or the production nightly run
    (02:15 / 02:20 Pacific) runs long or overlaps the 02:30 integrity check.

- **Daily rows written by the hourly summarizer, in place of `daily/open/`.**
  _Deferred 2026-11-18 (the user, session `sjvair-com-93`, branch
  `feature/period-daily-statistic`)._ That branch writes the current month, quarter, season and
  year rows nightly (through yesterday), but today's daily figure stays on the request-built
  `daily/open/`. Writing today's daily rows from the hourly summarizer (:45/:50) would retire
  that endpoint. It's deferred for three reasons: it removes an endpoint `@sjvair/sdk` uses, it
  adds work to the timing-sensitive hourly tasks, and it needs a guard so a late hourly run
  can't overwrite a final daily row. The branch merged as
  #342 on 2026-11-18. **Revisit when** the nightly task's production cost is known. It's a separate
  follow-up branch.

- **`schedule.hour_for_run` docstring overstates the integrity check.** _Deferred 2026-11-04
  (summary-rollup follow-up, sjvair.com #305)._ It implies `check_summary_integrity` catches a
  late run, but when both hourly jobs (monitors and regions) are an hour late together the check
  doesn't flag it. Docs only; the behavior is as designed. **Revisit when** someone next edits
  `camp/apps/summaries/schedule.py`.

## Monitors and imports

- **AirNow −999 hours are still stored in production.** _Found 2026-11-09; deferred
  2026-11-28 (the user)._ AirNow sends −999 for a missing hour. The importer has skipped it since
  sjvair.com a7507e9d, but 1,823 older hours remain in 32 AirNow monitors (2022-01-26 to 2026-10-21),
  and their summaries and their regions' count them. **Why deferred:** the first version of the fix
  would have re-imported five years for every monitor. A sjvair.com session will fix only the
  affected days and the periods above them. **Revisit when** the user starts that session; the
  coordinator has its prompt.

- **The live CIMIS imports missed hours in November 2026.** _Found 2026-12-02._ About 54 hours per station
  were missing in production until that day's re-stamp filled them. The cause is unknown. **Why deferred:**
  the data is whole again. **Revisit when** a station has missing hours after 2026-12-02, or with the next
  CIMIS work.

- **CIMIS ETr is never stored.** _Deferred 2026-12-02 (the user; found in the production
  `cimis-restamp` dry run)._ ETr (alfalfa reference evapotranspiration, `HlyAsceEtr`) is meant to be
  saved like ETo: the CIMIS model maps it with `'summarize': True`, it has an entry model, the meta
  catalog lists it (bar chart, sum rollup), and the import requests `hly-asce-etr`. But all 23 stations
  hold 0 `etr` rows, on production and the local stack. The import's `readings()` skips an item without
  an error when the record lacks it, CIMIS flags it unavailable (`Qc` `N`) or its value is empty, so the
  guess (not checked) is that CIMIS's hourly answers carry no usable `HlyAsceEtr`. Why deferred: it
  touches no air-quality data or post-deploy repair. To do: look at a raw CIMIS hourly response for
  `HlyAsceEtr`, then fix the import or drop ETr from the CIMIS config and the catalog. **Revisit when**
  sjvair.com next works on CIMIS, or before the dashboard offers ETr as a dataset.

- **The AQLite admin has no `device_id` or `organization` fields.** _Noted 2026-12-14._ `AQLiteAdmin`
  lists and filters by organization, but its form uses `MonitorAdmin`'s fieldsets, so a monitor can only be
  set up through the shell. **Revisit when** the next AQLite monitor is added.

## Pesticides

- **Fast pesticide totals for multi-county places.** _Deferred 2026-11-05 (sjvair.com #310
  final review)._ `pesticides/place/` sums a non-county place through the MTRS sections it
  touches. A place spanning several counties takes that path too: the SJV air district
  touches 24,090 sections, and its aggregate took about 5 s cold locally (cached for 24h
  afterwards; counties themselves take a fast path, ~1.2 s cold). Counting whole counties
  with `county__in` and only partial ones by section would fix it. **Revisit when** a
  widget uses a multi-county place (air district, legislative district) or cold requests
  show up as slow in production timing.

- **`pesticides/place/`: a buffer and a radius.** _Deferred 2026-11-06 (the pesticide place filters
  spec)._ The Pesticides explorer's region pages take a buffer (`regions/meta/` `buffers`), and its near-me
  pages a point with a radius, but `place/` takes only a region or a monitor. **The dashboard would ask
  for it. Why deferred:** nothing it shows needs it yet. **Revisit when** the dashboard wants "around this
  place" or "near me" pesticide totals.

- **The valley-wide `pesticides/locations/` answer may not fit the cache.** _Noted 2026-11-22
  (sjvair.com #351)._ Without an area it's about 1 to 1.5 MB, and the cache's limit is 1 MB an item. A
  refused write only logs "Could not cache", and each request then takes about 0.8 s. **Why
  deferred:** the dashboard hasn't asked for it since 2026-11-25. **Revisit if** another client does: a
  second GET should show `X-Cache-Status: HIT`.

- **Chemical re-imports don't retire cached notice days.** _Deferred 2026-11-16
  (sjvair.com [#335](https://github.com/SJVAir/sjvair.com/pull/335), session `sjvair-com-5a`)._
  `import_prop65`, `import_carbtac` and `import_comptox` don't bump the notices cache version, so
  `notices/active/?date=` answers for settled days can show `category`/IARC matches and
  `is_of_concern` up to 24 h stale after a reclassification. Why: rare and bounded at 24 h, and the
  fix (bump the notices version from those imports) touches import commands outside #335's spec.
  **Revisit if** a reclassification is visibly wrong on the dashboard's notices, or the next time
  those import commands change.

- **The Pesticides explorer doesn't read the new pesticide meta or class breaks.** _Deferred
  2026-11-16 (sjvair.com pesticide Map work, session `sjvair-com-5a`; the user's rule for that
  work: the Pesticides and Facility Emissions explorers must not change behaviour, only get more
  efficient)._ The explorer keeps its own templates and on-screen ranking. It doesn't read
  `pesticides/meta/` `notes`, `badges` or `ramp`, or the valley-wide `classes` the dashboard's Map
  uses, so the two can shade the same section differently. **Revisit when** someone decides the
  explorer should match the dashboard's valley-wide shading, or when the explorer's copy is next
  reworked.
