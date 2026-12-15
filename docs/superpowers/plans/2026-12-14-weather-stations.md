# Weather stations API Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let a client list CIMIS weather stations with their latest reading of one entry type
(`monitors/<entry_type>/current/?dataset=weather`) and colour it from server scales
(`monitors/weather/meta/`), with every existing `current/` response byte-for-byte unchanged.

**Architecture:** `CurrentData` gains the monitor list's `dataset` parameter through a small mixin
shared with `MonitorList` (validation before the cache, `air-quality` sharing the default cache
key). The `weather` branch selects the dataset's opt-in monitor types whose `ENTRY_CONFIG` holds the
entry type, in place of `get_public()` + `published_for()`; the rest of the query is today's. A new
`MonitorWeatherMeta` endpoint serves five `Scale`s from `camp/apps/monitors/cimis/scales.py` plus a
siting note, shaped like `hms/meta/`. The catalog's weather `meta_url` points at it.

**Tech Stack:** Django 5.2, django-resticus, Django cache (locmem in tests), pytest in the
`sjvair-com-test` podman image.

**Spec:** `docs/superpowers/specs/2026-12-14-weather-stations-api-design.md` (the layer's main
design: map-sdk's `docs/superpowers/specs/2026-12-14-weather-stations-layer-design.md`).

## Global Constraints

- Anti-goals: no change to a `current/` response without `dataset` (status, `Content-Type`, body
  bytes, cache key, `X-Cache-Status` sequence, query count); no change to `monitors/meta/`; no change
  to the Pesticides or Facility Emissions explorers; no production command (migration, fixture,
  backfill, cache clear). This feature needs no migration.
- The spec's `current/<entry_type>/` is the existing route `monitors/<entry_type>/current/`, URL name
  `api:v2:monitors:current-data`. Do not add a route for it.
- `dataset` values: absent or `air-quality` (default) or a value of `settings.MONITOR_OPT_IN_TYPES`
  (today `weather`). Anything else, blank included, is `400` `{'error': f'Unknown dataset: {dataset}.'}`
  with `Cache-Control: no-cache`, checked before the cache, exactly as `MonitorList.get`.
- `CurrentData.cache_key_version` stays `2`; `cache_refresh_kwargs`/`cache_refresh_qs` unchanged (weather
  is not prewarmed; the deferral is recorded in Task 5).
- New endpoint: `monitors/weather/meta/`, class `MonitorWeatherMeta`, URL name
  `api:v2:monitors:weather-meta`, routed before `<monitor_id>/`. `Cache-Control: public, max-age=3600`,
  no server cache.
- Scale ids (`temperature`, `humidity`, `dewpoint`, `windspeed`, `precipitation`) and level `key`s are
  permanent. `kind: "range"`, every level `tier: None`, `guidance: ""`; `averaging_hours`,
  `daily_statistic(_label)`, `period_statistic(_label)` all `None`. Units and labels come from the entry
  models (`°F`, `%`, `°F`, `mph`, `in`; "Temperature", "Humidity", "Dew Point", "Wind Speed",
  "Precipitation"). Labels, descriptions and the note text are lazy translations (`gettext_lazy`).
- Siting note text, verbatim: "Measured 2 m above irrigated grass at agricultural weather stations,
  so readings can run cooler and more humid than nearby streets."
- Code style: Django `TestCase` with plain `assert`, single quotes, as the surrounding files.
- Local stack is podman, not docker, and sends real texts: no subscription or alert writes. Keep
  minutes :40–:50 of each hour clear of migrations, fixture loads, bulk writes and container restarts
  (start the full suite outside that window). No servers are started for this plan.
- No AI attribution in commits, PR text or docs. Never print or commit a key; `.env.test` is
  git-ignored and must stay uncommitted.

**Test command.** First, once: `.env.test` is git-ignored (`.gitignore` line `.env.test`); copy it with
`cp /home/alex/workspace/sjvair/sjvair.com/.env.test /home/alex/workspace/sjvair/sjvair.com/.worktrees/weather-stations/`
and check `git status --short` does not list it. Then, from the worktree:

```bash
podman run --rm --network sjvaircom_sjvair-net --env-file .env.test -e BAM_MIRROR_ENABLED=0 \
  -e TWILIO_AUTH_TOKEN=test-token \
  -v /home/alex/workspace/sjvair/sjvair.com/.worktrees/weather-stations:/app:z -w /app \
  sjvair-com-test:latest pytest <paths>
```

Below, "Run: `T <paths>`" means this command with `<paths>` (add `-v` freely). One harmless
"fatal: not a git repository" line may appear.

## Review Focus

1. `MONITOR_OPT_IN_TYPES` naming a dataset with no registered subclass must give `[]`, never every
   monitor (an empty `Q()` filters nothing): Task 2 `test_opt_in_without_type_lists_none`.
2. Near-miss values (`?dataset=Weather`, `?dataset=%20`) are 400s and never cached: Task 2
   `test_near_miss_datasets_400`.
3. Repeated params: `?dataset=weather&dataset=air-quality` reads the last value (`request.GET.get`), so it
   must return the default body and share the default key; the reverse order is weather with its own key:
   Task 2 `test_repeated_dataset_uses_last_value`.
4. The weather query count must not grow with the number of stations (about 40 in production):
   Task 2 `test_weather_query_count_flat`.
5. Only opt-in types: a PurpleAir monitor with a fresh temperature and a CIMIS station without a position
   are both left out of `?dataset=weather`: Task 2 `test_weather_only_positioned_cimis`.

---

### Task 1: Byte pin of `current/` against the base code

Must run before any change to `CurrentData`. The pin compares today's `endpoints.CurrentData` with a
verbatim frozen copy of it, on the same data, so it needs no frozen clock or fixed ids; the cache key is
pinned as a literal.

**Files:**
- Create: `camp/api/v2/monitors/tests/test_current_pin.py`

**Interfaces:**
- Produces: `class BaseCurrentData` in that test module: a verbatim copy of `CurrentData` as of
  `b8f9d7f7` (class body unchanged, bases `CachedEndpointMixin, MonitorMixin, EntryTypeMixin,
  generics.ListEndpoint` imported from `camp.api.v2.monitors.endpoints`), with a docstring saying it is
  the pre-`dataset` default path and must only change deliberately with the default `current/` output.
- Produces: helpers `body(response) -> bytes` (`b''.join(response.streaming_content)` if
  `response.streaming`, else `response.content`) and `fetch(view, entry_type, params=None) -> HttpResponse`
  (RequestFactory GET on `reverse('api:v2:monitors:current-data', kwargs={'entry_type': entry_type})`).
  Task 2 imports them.

- [ ] **Step 1: Write the pin.** `class CurrentPinTests(TestCase)`, `fixtures = ['purple-air.yaml',
  'default-calibrations.yaml']`, `cache.clear()` in `setUp` and `tearDown`. Data in `setUp`: the
  fixture PurpleAir (sensor 8892) with `create_hourly_data_for_monitor(..., minutes=5)`; the VOZBox from
  `PublishedEntryTypeTests.setUp` (PM25 a/b and calibrated O3 via `processors.VOZBox_QuinnCal`); a CIMIS
  station (`station_number='2'`, positioned) with Temperature and Humidity entries now; a hidden PurpleAir
  with PM25 now; a PurpleAir whose only PM25 is `MONITOR_ACTIVE_WINDOW_DAYS + 1` days old. Tests, each for
  `entry_type in ('pm25', 'o3', 'temperature')` and under both `MONITOR_HEALTHY_THRESHOLD=0` and the
  default setting:
  - `test_body_matches_base`: with the cache cleared before each view, `fetch(current_data, …)` and
    `fetch(BaseCurrentData.as_view(), …)` have equal `status_code`, `['Content-Type']` and `body()`.
    Also assert the pm25 body under threshold 0 contains the fixture PurpleAir's id and no CIMIS id
    (the pin compares a non-empty answer).
  - `test_cache_sequence`: bare GET → `X-Cache-Status == 'MISS'`; again → `'HIT'` with the same bytes;
    `?_cc=1` → `'BYPASS'` with the same bytes.
  - `test_cache_key_literal`: a `CurrentData()` with `request` = bare GET and `kwargs={'entry_type': et}`
    gives `get_view_cache_key() == 'camp.api.v2.monitors.endpoints.CurrentData|v:2|kw:' +
    hashlib.sha1(f'entry_type={et}'.encode()).hexdigest()` (no `|q:` segment), and the same with
    `?_cc=1`.
  - `test_query_count_matches_base`: `CaptureQueriesContext` around each view (cache cleared) gives the
    same number of queries.
- [ ] **Step 2: Run on the base code.** Run: `T camp/api/v2/monitors/tests/test_current_pin.py`.
  Expected: all pass (no `CurrentData` change exists yet; `git diff --stat main -- camp/` is empty).
- [ ] **Step 3: Prove the pin bites.** Temporarily change `endpoints.CurrentData.get_queryset`'s
  `order_by('name', 'id')` to `order_by('-name', 'id')`, run the same command: `test_body_matches_base`
  fails. Then `git checkout camp/api/v2/monitors/endpoints.py`, run again: passes.
- [ ] **Step 4: Commit.**

```bash
git add camp/api/v2/monitors/tests/test_current_pin.py
git commit -m "test(monitors): pin current/ responses before the dataset parameter"
```

### Task 2: `?dataset=` on `current/`

**Files:**
- Modify: `camp/api/v2/monitors/endpoints.py` (new `DatasetParamMixin`; `MonitorList`, `CurrentData`)
- Modify: `camp/api/v2/monitors/tests/test_endpoints.py` (`MonitorListDatasetTests.test_closest_current_unchanged`
  becomes closest-only: `current/` with `dataset=weather` now lists CIMIS by design)
- Create: `camp/api/v2/monitors/tests/test_current_dataset.py`

**Interfaces:**
- Consumes: `body`, `fetch` from `test_current_pin.py` (Task 1).
- Produces, in `endpoints.py`, `class DatasetParamMixin` (placed before `CachedEndpointMixin` in the
  bases so `get` validates ahead of the cache):
  - `get_datasets(self) -> set[str]`: `{'air-quality', *settings.MONITOR_OPT_IN_TYPES.values()}`.
  - `get_dataset(self) -> str`: `self.request.GET.get('dataset')`, or `'air-quality'` when absent.
  - `get(self, request, *args, **kwargs)`: `MonitorList.get`'s current validation body, moved here.
  - `get_cache_key_params(self)`: `MonitorList.get_cache_key_params`'s current body, moved here.
  - `MonitorList` becomes `class MonitorList(DatasetParamMixin, CachedEndpointMixin, MonitorMixin,
    generics.ListEndpoint)` with those two methods removed; its `get_queryset` is unchanged.
  - **The list's cache keys stay byte-identical** (so no stale entry is served under a changed
    key, and `MonitorList.cache_key_version` is not bumped). Before moving any code, add
    `test_list_cache_keys_unchanged` to `test_endpoints.py`: `get_view_cache_key()` for
    `monitors/`, `?dataset=air-quality`, `?dataset=weather` and `?dataset=weather&type=cimis`,
    pinned as literals captured from `main` (`b8f9d7f7`; `endpoints.py` last changed in
    `ce450f4e`). Run it on the base code first, then after the move. If a key would change, stop
    and bump `MonitorList.cache_key_version` instead, and say so in the PR.
  - `class CurrentData(DatasetParamMixin, CachedEndpointMixin, MonitorMixin, EntryTypeMixin,
    generics.ListEndpoint)`. `get_queryset`: when `get_dataset() == 'air-quality'`, today's code path
    unchanged. Otherwise `types = [s for s in Monitor.get_opt_in_subclasses(dataset) if self.entry_model
    in s.ENTRY_CONFIG]`; no types → `return []`; else `super().get_queryset().filter(is_hidden=False)`
    `.filter(<OR of s.type_queryset_filter()>)` `.filter(position__isnull=False)`, then the same active
    `Exists`, `order_by('name', 'id')`, `MonitorFilter` and `with_latest_entry(self.entry_model)` as the
    default path (no PM2.5 health filter). Factor the shared tail into one private method so both paths
    use it; the default path's SQL and query count must not change. Update the class docstring to
    mention `?dataset=`.

- [ ] **Step 1: Write the failing tests.** `class CurrentDatasetTests(TestCase)`, `fixtures =
  ['purple-air.yaml', 'default-calibrations.yaml']`, `cache.clear()` in `setUp`/`tearDown`. `setUp`:
  CIMIS `a` (positioned) with Temperature now and Humidity `5 h` old (CIMIS `last_active_limit` is
  14400 s), CIMIS `hidden` (`is_hidden=True`) and CIMIS `stale` (only entry
  `MONITOR_ACTIVE_WINDOW_DAYS + 1` days old), each with Temperature. `ids(content)` = list of row ids.
  - `test_weather_lists_active_visible_cimis`: `fetch(current_data, 'temperature', {'dataset': 'weather'})`
    is 200 and ids `== [str(a.pk)]`; the row's `type == 'cimis'`.
  - `test_latest_is_raw_reading`: that row's `latest['value']` equals the Temperature value created, its
    stage is raw (`entry_models.Temperature.Stage.RAW`), and there is no `cimis`/`temperature`
    `DefaultCalibration` row (`assert not DefaultCalibration.objects.filter(monitor_type='cimis').exists()`).
  - `test_is_active_per_entry_type`: temperature row `is_active is True`; humidity row for `a`
    `is_active is False` and still listed.
  - `test_entry_type_not_in_dataset_is_empty`: `pm25` and `o3` with `dataset=weather` → 200, `data == []`.
  - `test_unknown_dataset_400_not_cached`: for `'bogus'` and `''`: status 400, body
    `{'error': f'Unknown dataset: {value}.'}`, `Cache-Control == 'no-cache'`; a second identical GET is
    400 again and has no `X-Cache-Status` header.
  - `test_near_miss_datasets_400`: `'Weather'` and `' '` → 400.
  - `test_air_quality_matches_default_and_shares_entry`: bare GET (MISS) then `?dataset=air-quality` →
    `X-Cache-Status == 'HIT'` and identical `body()`, for `pm25` and `o3`; the `CurrentData` cache key
    for `dataset=air-quality` equals the bare one.
  - `test_weather_cached_separately`: warm bare `temperature` (assert its body has no CIMIS id), then `?dataset=weather` is `MISS` and lists `a`; the bare URL again is `HIT` without CIMIS; the
    weather key differs from the bare key.
  - `test_opt_in_without_type_lists_none`: `override_settings(MONITOR_OPT_IN_TYPES={'not-a-type':
    'weather'})` → `dataset=weather` is 200 with `[]`.
  - `test_repeated_dataset_uses_last_value`: `[('dataset', 'weather'), ('dataset', 'air-quality')]`
    returns the default body and the default key; `[('dataset', 'air-quality'), ('dataset', 'weather')]`
    lists `a` under a key unequal to the default.
  - `test_weather_query_count_flat`: `CaptureQueriesContext` on `dataset=weather` (`_cc=1`) with 1, then
    with 6 active CIMIS stations: equal counts.
  - `test_weather_only_positioned_cimis`: add a fixture PurpleAir Temperature entry now and a CIMIS with
    `position=None` and Temperature now: neither id is in the weather list.
  - `test_device_filter_applies`: `{'dataset': 'weather', 'device': 'PurpleAir'}` → `[]`.
  In `test_endpoints.py`, `test_closest_current_unchanged` keeps only the `closest_monitor` loop entry
  (rename `test_closest_ignores_dataset`).
- [ ] **Step 2: Run them to see them fail.** Run: `T camp/api/v2/monitors/tests/test_current_dataset.py`.
  Expected: failures (weather lists nothing, bogus is 200, air-quality is a MISS).
- [ ] **Step 3: Implement** the interfaces above in `endpoints.py`.
- [ ] **Step 4: Run.** Run: `T camp/api/v2/monitors/tests/`. Expected: all pass, the Task 1 pin included
  (byte-identical default bodies, same keys, same query counts).
- [ ] **Step 5: Pin against the restored base file.** `git show b8f9d7f7:camp/api/v2/monitors/endpoints.py
  > camp/api/v2/monitors/endpoints.py`; Run: `T camp/api/v2/monitors/tests/test_current_pin.py`:
  passes (the frozen copy is the base code). `git checkout camp/api/v2/monitors/endpoints.py`; run the
  pin again: passes.
- [ ] **Step 6: Commit.**

```bash
git add camp/api/v2/monitors/endpoints.py camp/api/v2/monitors/tests/test_endpoints.py \
  camp/api/v2/monitors/tests/test_current_dataset.py
git commit -m "feat(monitors): opt-in ?dataset= on current/, weather from CIMIS"
```

### Task 3: Weather scales and `monitors/weather/meta/`

**Files:**
- Create: `camp/apps/monitors/cimis/scales.py`
- Modify: `camp/api/v2/monitors/endpoints.py` (`MonitorWeatherMeta`)
- Modify: `camp/api/v2/monitors/urls.py` (route beside `weather/place/`)
- Create: `camp/api/v2/monitors/tests/test_weather_meta.py`

**Interfaces:**
- Produces: `get_weather_scales() -> list[Scale]` in `cimis/scales.py`, in the order temperature,
  humidity, dewpoint, windspeed, precipitation; `id = Entry.entry_type`, `label = Entry.label`,
  `units = Entry.units` for `entry_models.Temperature, Humidity, DewPoint, WindSpeed, Precipitation`.
  Levels as `(key, label, min, max, color)` tuples like `hms/scales.py`'s `_FIRE`, built into
  `ScaleLevel(key, label, color, tier=None, description=…, min, max)`.
- Produces: `WEATHER_NOTES` in `cimis/scales.py`: `{'siting': {'key': 'siting', 'text': <lazy siting
  text>, 'applies_to': ['temperature', 'humidity', 'dewpoint']}}`.
- Produces: `class MonitorWeatherMeta(generics.Endpoint)` in `endpoints.py`, `get` returning
  `http.Http200({'data': {'scales': {s.id: s.to_json() for s in get_weather_scales()}, 'notes':
  WEATHER_NOTES}})` with `Cache-Control: public, max-age=3600` (as `HMSMeta`); route
  `path('weather/meta/', endpoints.MonitorWeatherMeta.as_view(), name='weather-meta')`.

- [ ] **Step 1: Confirm the two NWS sources (the implementer fetches them).** Search weather.gov for
  (a) the National Weather Service's dew point comfort guidance and (b) its Beaufort wind scale page;
  fetch each and confirm on the page: (a) comfort bands that support the spec's dew point table; (b) Beaufort steps in mph
  that support the spec's wind table (its steps to 25 mph, then grouped). Record each as
  `{'name': <page's publisher and title>, 'url': <the fetched URL>}` (`DEWPOINT_SOURCE`,
  `BEAUFORT_SOURCE`). If a page's numbers disagree with the spec's table, stop and report to the user;
  do not change the table. The other three scales have `source = None`.
- [ ] **Step 2: Write the failing tests** (`class WeatherMetaTests(TestCase)`, no fixtures, `Client`
  GET on `reverse('api:v2:monitors:weather-meta')`):
  - `test_url_and_cache_control`: `reverse(...) == '/api/2.0/monitors/weather/meta/'`; 200;
    `Cache-Control == 'public, max-age=3600'`.
  - `test_scale_tables`: for each scale, `[(l['key'], l['label'], l['min'], l['max'], l['color']) for l in
    levels]` equals the spec's table (copy the five tables from spec §2 "The scales" as a module-level
    `EXPECTED` dict; first-level `min` `None` for temperature and dewpoint, `0` for the others; top `max`
    `None`).
  - `test_levels_contiguous_and_unique`: each level's `max` equals the next level's `min`; keys unique per
    scale.
  - `test_units_and_labels_from_entries`: `scales[E.entry_type]['units'] == E.units` and `label ==
    str(E.label)` for the five entry models; `set(scales) == {'temperature', 'humidity', 'dewpoint',
    'windspeed', 'precipitation'}`.
  - `test_level_shape`: every level `tier is None`, `guidance == ''`, `description` non-empty; every scale
    `kind == 'range'` and its five statistic fields `None`; `dewpoint['source']['url']` and
    `windspeed['source']['url']` start with `https://www.weather.gov/`; the other three `source is None`.
  - `test_siting_note`: `notes == {'siting': {'key': 'siting', 'text': <verbatim text>, 'applies_to':
    ['temperature', 'humidity', 'dewpoint']}}`.
  - `test_monitor_meta_unchanged`: `monitors/meta/`'s `data['entries'][et]['scale'] is None` for
    `et` in `temperature`, `humidity`, `dewpoint`, `windspeed`, `precipitation` (guards the decision to
    keep weather out of `monitors/meta/`).
- [ ] **Step 3: Run them to see them fail.** Run: `T camp/api/v2/monitors/tests/test_weather_meta.py`.
  Expected: `NoReverseMatch` for `weather-meta`.
- [ ] **Step 4: Implement** the interfaces. Level descriptions: one plain, short line per level saying
  what it feels like or means; for dew point and wind, from the confirmed source's wording (e.g. Sticky:
  "Muggy; most people notice the moisture."), SJVAir's own for the rest.
- [ ] **Step 5: Run.** Run: `T camp/api/v2/monitors/tests/`. Expected: all pass.
- [ ] **Step 6: Commit.**

```bash
git add camp/apps/monitors/cimis/scales.py camp/api/v2/monitors/endpoints.py \
  camp/api/v2/monitors/urls.py camp/api/v2/monitors/tests/test_weather_meta.py
git commit -m "feat(monitors): weather scales at monitors/weather/meta/"
```

### Task 4: Catalog `meta_url`

**Files:**
- Modify: `camp/api/v2/meta/catalog.py` (`_weather`: `meta_url=reverse('api:v2:monitors:weather-meta')`)
- Modify: `camp/api/v2/meta/tests/test_catalog.py` (`test_meta_urls`)

**Interfaces:**
- Consumes: URL name `api:v2:monitors:weather-meta` (Task 3).

- [ ] **Step 1: Failing test.** In `test_meta_urls` add `assert by_id['weather']['meta_url'] ==
  reverse('api:v2:monitors:weather-meta')` and `assert by_id['air-quality']['meta_url'] ==
  reverse('api:v2:monitors:monitor-meta')`.
- [ ] **Step 2: Run.** Run: `T camp/api/v2/meta/tests/test_catalog.py`. Expected: the weather assertion
  fails (`/api/2.0/monitors/meta/`).
- [ ] **Step 3: Implement** the one-line change.
- [ ] **Step 4: Run.** Run: `T camp/api/v2/meta/`. Expected: all pass.
- [ ] **Step 5: Commit.**

```bash
git add camp/api/v2/meta/catalog.py camp/api/v2/meta/tests/test_catalog.py
git commit -m "feat(meta): weather catalog meta_url points at monitors/weather/meta/"
```

### Task 5: Docs, deferral, full checks, PR

**Files:**
- Modify: `CLAUDE.md`
- Create only if a lesson cost time: `docs/working-notes.md`
- Modify (other repo, uncommitted): `/home/alex/workspace/sjvair/data-dashboard/DEFERRED.md`

- [ ] **Step 1: CLAUDE.md.** (a) In "### API", the `current/` line gains: `?dataset=` as on the monitor
  list (`air-quality` default, `weather` lists CIMIS stations whose type produces the entry type, raw
  default-stage reading, no `DefaultCalibration` needed; unknown or blank is a 400; `air-quality` shares
  the default cache entry; weather is not prewarmed). (b) In "## Published Map Entry Types", one sentence:
  the `DefaultCalibration` switch governs the default (air-quality) `current/`; `?dataset=weather` uses
  `ENTRY_CONFIG` instead. (c) In "## Metadata Endpoints" → "Domain meta endpoints", add
  `monitors/weather/meta/`: weather `scales` keyed by entry-type id (`camp/apps/monitors/cimis/scales.py`,
  temperature, humidity, dewpoint, windspeed, precipitation, a day's total for precipitation) and
  `notes.siting`; the catalog's weather `meta_url`; `monitors/meta/` stays scale-less for weather on
  purpose (it would add bands to the dashboard's weather charts).
- [ ] **Step 2: Lessons.** Anything in Tasks 1–4 that cost time goes into `docs/working-notes.md` (create
  it with a `# Working notes` heading and dated entries) or CLAUDE.md. Skip if none.
- [ ] **Step 3: Explorers unchanged.** Run: `T camp/api/v2/pesticides camp/apps/pesticides
  camp/api/v2/emissions camp/apps/emissions`. Expected: all pass. `git diff --stat main -- camp/apps/pesticides
  camp/apps/emissions camp/api/v2/pesticides camp/api/v2/emissions camp/utils/views.py` is empty.
- [ ] **Step 4: Full suite** (start outside :40–:50). Run: `T -n 4 --dist loadscope` (no path), output
  `tee`d to the scratchpad. Expected: all pass; report the pass count in plain words.
- [ ] **Step 5: Commit docs.**

```bash
git add CLAUDE.md docs/working-notes.md  # the latter only if created
git commit -m "docs: dataset parameter on current/ and monitors/weather/meta/"
```

- [ ] **Step 6: Write the deferral in data-dashboard (do not commit).** In
  `/home/alex/workspace/sjvair/data-dashboard/DEFERRED.md`, "## Platform & infrastructure", add an entry
  in the file's style: **Prewarm the weather `current/` URLs (sjvair.com).** _Deferred 2026-12-14
  (weather stations layer, sjvair.com PR <number>)._ Why: `cache_refresh_qs` is one query string for all
  of `CurrentData`'s `cache_refresh_kwargs`, so warming `?dataset=weather` too needs `CachedEndpointMixin`
  to take a list of query-string sets, a change to every cached endpoint (the explorers included), for a
  cold compute of about 40 stations at most once per reading per 90 s. Revisit: weather `current/` misses
  show up as slow in the logs, or more opt-in datasets get map layers. Committing and pushing it to
  data-dashboard's `main` needs the user's yes: ask, and leave it uncommitted until then.
- [ ] **Step 7: Push and open the PR.** `git push -u origin feat/weather-stations`, then
  `gh pr create --base main --title "Weather stations: ?dataset= on current/ and monitors/weather/meta/"`
  with a body that has: what changed (the three endpoints/changes and the catalog link); that default
  `current/` responses are byte-pinned against the base code (Task 1) and unchanged; no migration,
  fixture or cache clear, merging deploys it; the scale colours are proposals for review (list the five
  tables or link the spec); the two NWS source URLs used; "The weather `current/` URLs aren't
  prewarmed; the deferral is recorded in `../data-dashboard/DEFERRED.md`." Clients that use the
  new parameter and endpoint are stated only as this server's API. No attribution lines. Merging is the
  user's call.
