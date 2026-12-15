# Weather stations on the map: server API

_2026-12-14._ The server side of the "Weather Stations" map layer. The layer itself is designed
in map-sdk's `docs/superpowers/specs/2026-12-14-weather-stations-layer-design.md`, which has the
user's decisions, the markers and the release order. This spec covers only what sjvair.com adds.

## Why

monitor-map's Layers menu gains a "Weather Stations" row. Picking one of five readings
(Temperature, Humidity, Dew Point, Wind, Precipitation) shows it on every CIMIS station. The
server has the data, but no way to list stations with their latest reading, and no colour scales
for weather. Metadata is SJVAir's source of truth, so the scales are defined here.

## Decisions (the user, 2026-12-14)

- The weather scales go in a **new endpoint, `monitors/weather/meta/`**, not in `monitors/meta/`.
  `monitors/meta/` is unchanged: giving temperature or humidity a `scale` there would add colour
  bands to the dashboard's weather charts and let the web widget show temperature.
- The latest readings come from an **opt-in `?dataset=weather` on `current/<entry_type>/`**, not
  from `DefaultCalibration` rows. Rows alone wouldn't work (`get_public()` leaves opt-in types out
  of `current/`), and only PM2.5 and O3 are meant to be on the air-quality map.
- Precipitation shows **today's total since midnight (Pacific)**, from the existing bulk open-day
  summaries (`monitors/precipitation/summaries/daily/open/?type=cimis`). Nothing new for that.
- The catalog's weather `meta_url` points at the new endpoint. Only the dashboard copies
  `meta_url` (into `metaUrl`), and nothing reads it.

## Goals, non-goals, anti-goals

- Goal: a client can list the weather stations with their latest reading of one entry type, and
  colour it from server scales.
- Non-goal: weather on `at/` or `closest/`; region rows for weather; a scale for wind direction.
- Anti-goals (a failure even if it works): any change to a `current/` response without `dataset`;
  any change to `monitors/meta/`; any change to the Pesticides or Facility Emissions explorers; a
  production command (migration, fixture, backfill) to make it work.

## 1. `current/<entry_type>/?dataset=`

`CurrentData` (`camp/api/v2/monitors/endpoints.py`) takes `dataset`, with the same values and
meaning as the monitor list's (`MonitorList.get_datasets()`: `air-quality` or a value of
`settings.MONITOR_OPT_IN_TYPES`):

- **Absent, or `air-quality`:** exactly today's queryset and response. (`air-quality` is the
  default, as on the list.)
- **`weather`:** the dataset's opt-in monitor types (`Monitor.get_opt_in_subclasses('weather')`)
  in place of `get_public()`'s enabled types, still `is_hidden=False`, `position` not null, the
  same active window (`MONITOR_ACTIVE_WINDOW_DAYS`) and `MonitorFilter`. In place of
  `published_for()`, a type qualifies when its `ENTRY_CONFIG` holds the entry type. `latest` is
  chosen by `Monitor.choose_latest_entry`, which falls back to the default stage, so CIMIS's raw
  readings come through with no `DefaultCalibration` row. The PM2.5 health filter doesn't apply
  (CIMIS has no PM2.5).
- **An entry type the dataset doesn't produce** (e.g. `pm25` with `weather`): `200` with `[]`.
- **Any other value, blank included:** `400`, `no-cache`, validated before the cache, exactly as
  the list does (`MonitorList.get`: a blank `dataset` is a 400 there too). _Builder check, settled:
  same behaviour as the list._

The response shape is unchanged: `MonitorSerializer` rows with `is_active` (for this entry type)
and `latest`. CIMIS rows carry `type: "cimis"`, `device: "CIMIS Weather Station"`,
`last_active_limit` 14400. Wind is two calls (`windspeed`, `winddirection`), joined by the client.

**Cache:** the cache key already hashes every query parameter (`camp/utils/views.py`), so
`?dataset=weather` gets its own entry with no new code. Like the list (`MonitorList.
get_cache_key_params`), drop `dataset=air-quality` from the key so it shares the warmed default
entry. The background refresh (`cache_refresh_kwargs`) keeps warming only the default responses. A
weather request computes on a miss and is cached 90 s like the rest. Bump nothing for the default
path: its keys and bytes stay the same.

**Weather isn't prewarmed** (my call). `cache_refresh_qs` is one query string for every
`cache_refresh_kwargs` set, so adding `dataset=weather` there would replace the default warm, not
add to it. Warming both needs a change to `CachedEndpointMixin` (a list of query-string sets),
which every cached endpoint shares, the explorers included. A weather miss queries about 40
stations for one entry type, and the map asks at most once per reading per 90 s, so a cold compute
is cheap. Recorded in `../data-dashboard/DEFERRED.md` under "sjvair.com" (another repo: written
when this PR opens, committed on data-dashboard's `main`, and named in this PR's description):
prewarm the weather `current/` URLs. Why: needs a shared-mixin change for a small query. Revisit:
weather `current/` misses show up as slow in the logs, or more opt-in datasets get map layers.

## 2. `monitors/weather/meta/`

A new endpoint, `MonitorWeatherMeta`, URL name `api:v2:monitors:weather-meta`, routed before
`<monitor_id>/` like `weather/place/`. Shaped like `hms/meta/`:

```json
{"data": {
  "scales": {"temperature": <Scale>, "humidity": <Scale>, "dewpoint": <Scale>,
             "windspeed": <Scale>, "precipitation": <Scale>},
  "notes": {"siting": {"key": "siting", "text": "...", "applies_to": ["temperature", "humidity", "dewpoint"]}}
}}
```

- Scales use `camp/utils/scales.py`'s `Scale` (`kind: "range"`, every level `tier: null`,
  `guidance: ""`, `averaging_hours`/`daily_statistic`/`period_statistic` and their labels `null`).
  Scale ids are catalog entry-type ids, and level `key`s are permanent, like every scale.
- The scales live in a new `camp/apps/monitors/cimis/scales.py` (`get_weather_scales()`), labels
  and descriptions as lazy translations. Units come from the entry models (`°F`, `%`, `mph`, `in`).
- `Cache-Control: public, max-age=3600`, as `hms/meta/`. It's computed from constants, so no
  server cache.
- `notes.siting.text`: "Measured 2 m above irrigated grass at agricultural weather stations, so
  readings can run cooler and more humid than nearby streets." (`applies_to` lists the scales it
  belongs under.)

### The scales

Ranges are half-open (`min <= value < max`); the first level's `min` is `null` (unbounded) where
shown as "under", and the top level's `max` is `null`. Colours are proposals for the user to check
when reviewing.

**`temperature`** (°F, "Temperature"), SJVAir's own (`source: null`):

| key | label | min | max | color |
|---|---|---|---|---|
| `freezing` | Freezing | null | 32 | `#4c6edb` |
| `cold` | Cold | 32 | 50 | `#6fa8dc` |
| `cool` | Cool | 50 | 65 | `#8fd3c7` |
| `mild` | Mild | 65 | 80 | `#a6d96a` |
| `warm` | Warm | 80 | 90 | `#fee08b` |
| `hot` | Hot | 90 | 100 | `#fdae61` |
| `very-hot` | Very hot | 100 | 110 | `#f46d43` |
| `extreme-heat` | Extreme heat | 110 | null | `#a50026` |

**`humidity`** (%, "Humidity"), SJVAir's own:

| key | label | min | max | color |
|---|---|---|---|---|
| `very-dry` | Very dry | 0 | 20 | `#a6611a` |
| `dry` | Dry | 20 | 40 | `#dfc27d` |
| `comfortable` | Comfortable | 40 | 60 | `#cfe3d4` |
| `humid` | Humid | 60 | 80 | `#80cdc1` |
| `very-humid` | Very humid | 80 | null | `#018571` |

**`dewpoint`** (°F, "Dew Point"), after the National Weather Service's comfort guidance (the
builder confirms the NWS page and its wording, and sets `source` to it):

| key | label | min | max | color |
|---|---|---|---|---|
| `very-dry` | Very dry | null | 40 | `#dfc27d` |
| `comfortable` | Comfortable | 40 | 55 | `#80cdc1` |
| `sticky` | Sticky | 55 | 65 | `#35978f` |
| `oppressive` | Oppressive | 65 | null | `#01665e` |

**`windspeed`** (mph, "Wind Speed"), the Beaufort scale's steps to 25 mph, then grouped
(`source`: the NWS Beaufort wind scale page; the builder confirms the URL):

| key | label | min | max | color |
|---|---|---|---|---|
| `calm` | Calm | 0 | 1 | `#d9d9d9` |
| `light-air` | Light air | 1 | 4 | `#efedf5` |
| `light-breeze` | Light breeze | 4 | 8 | `#dadaeb` |
| `gentle-breeze` | Gentle breeze | 8 | 13 | `#bcbddc` |
| `moderate-breeze` | Moderate breeze | 13 | 19 | `#9e9ac8` |
| `fresh-breeze` | Fresh breeze | 19 | 25 | `#807dba` |
| `strong` | Strong | 25 | 39 | `#6a51a3` |
| `gale` | Gale | 39 | null | `#3f007d` |

**`precipitation`** (in, "Precipitation"), bands for **a day's total**, SJVAir's own:

| key | label | min | max | color |
|---|---|---|---|---|
| `none` | None | 0 | 0.01 | `#d9d9d9` |
| `light` | Light | 0.01 | 0.10 | `#c6dbef` |
| `moderate` | Moderate | 0.10 | 0.50 | `#6baed6` |
| `heavy` | Heavy | 0.50 | 1.00 | `#2171b5` |
| `very-heavy` | Very heavy | 1.00 | null | `#08306b` |

Each level has a one-line `description`: from the credited source's wording where there is one
(Beaufort, NWS), SJVAir's own otherwise. The builder writes them; they are plain, short, and say
what it feels like or means (e.g. Sticky: "Muggy; most people notice the moisture.").

## 3. Catalog

`_weather()` in `camp/api/v2/meta/catalog.py` sets `meta_url` to
`reverse('api:v2:monitors:weather-meta')`. Nothing else in the catalog changes.

## Tests

- **Byte pin (the coordinator's ask):** before changing `CurrentData`, capture the base code's
  `current/pm25/` and `current/o3/` responses (status, `Content-Type`, body, cache behaviour) for a
  fixture set that includes a CIMIS station, and prove the pin by running it against the restored
  base file. `?dataset=air-quality` returns the same body and shares the bare URL's cache entry.
- `?dataset=weather`: CIMIS stations only, hidden ones out, inactive-window ones out, `latest` is
  the raw reading, `is_active` per entry type; `pm25` gives `[]`; `?dataset=bogus` and `?dataset=` are 400s and are
  never cached; the default and weather responses don't share a cache entry.
- `monitors/weather/meta/`: the five scales, levels contiguous (each `max` is the next `min`),
  keys unique, units match the entry models, `Cache-Control`.
- Catalog: weather's `meta_url` is the new URL; air-quality's is unchanged.
- The explorers: their existing tests pass unchanged (no explorer code or endpoint is touched).

## Deploy

No migration, fixture, backfill or cache clear. Merging to `main` deploys it. Nothing for the user
to run in production.

## Docs

`CLAUDE.md`: the `dataset` parameter under "Metadata Endpoints"/the map endpoints, and
`monitors/weather/meta/` beside the other domain meta endpoints. A `docs/working-notes.md` entry
for anything that costs time.

## Calls made by the designer (check these)

- A blank `?dataset=` is a `400`, as on the list.
- `dataset=air-quality` shares the default cache entry; no new caching code.
- The weather `current/` URLs aren't prewarmed (deferred, above).
