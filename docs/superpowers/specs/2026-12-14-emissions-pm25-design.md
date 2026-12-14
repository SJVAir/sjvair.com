# Facility PM2.5 from CARB's Pollution Mapping Tool (short design)

Approved by Derek 2026-12-14.

## Why

Partners (e.g. Tim Tyner) want to find PM2.5-emitting facilities in the Facility
Emissions Explorer (`/tools/emissions/`). We import CEIDARS from CARB's facility
search outputs, which carry total PM (`PMT`) and PM10 but no PM2.5. CARB's
Pollution Mapping Tool (https://www.arb.ca.gov/carbapps/pollution-map/) loads
processed per-year facility files that do carry `PM2_5`: CARB's estimate from
total PM via particle size profiles per source type, not a facility-reported value.

## Source (revised 2026-12-14)

The first draft named `a{yy}_facemsall*.txt`; that file is CARB's GHG (MRR) reporter
table (~146 SJV facilities a year, all years 2008-2024 in one file), not CEIDARS.
The figures quoted for it earlier (2,358 rows, ~21,800 tons) summed every year.

Every CEIDARS facility's figures come from the endpoint the map's marker popups call:

`https://www.arb.ca.gov/app/json/json03.php?geoid='{CO}_{AB}_{DIS}_{FACID}'&rpt=a24_cei_facems_geoid&json=y`

- One call per facility returns all years 2008-2024: header row then data rows with
  `YEAR, CO, AB, DIS, FACID, PMT, PM10T, PM2_5T, NH3T, ..., ACUTE_SCORE, CHRON_SCORE,
  CANC_SCORE, GEOID`. Body is JSONP-ish: wrapped in `( ... );`, numbers like `.716`.
- No bulk form: a `year=` request returns an empty list. The `a24` report prefix is the
  current release; the marker file `./data/ceifacmarkerdata2024.txt` lists facilities.
- Etiquette (Derek, 2026-12-14): one request per second, only facilities we already
  hold, run once a year when CARB publishes. ~8k requests, ~2.25 h. We also ask CARB
  for a bulk extract and switch if one arrives.

## Goals (revised 2026-12-14)

1. New `EmissionsRecord.pm25` (tons/yr, null when unknown), filled by a new command
   (`import_pollution_map`) that calls the endpoint once per facility we hold
   (1 request/s), matches rows on (county number, district, FACID, year) to existing
   records, and never creates facilities or records. Resumable (skip facilities already
   fetched for this release unless `--refresh`), `--limit`/`--facility` for testing,
   counts unmatched years and failed requests, retries politely on errors.
2. The report prefix (`a24`) is discovered from the map page's active (uncommented)
   `rpt=` reference, with a pinned fallback; a missing/changed prefix fails loudly.
3. PM2.5 in the explorer's pollutant picker, and the default criteria pollutant
   (`DEFAULT_CRITERIA = 'pm25'`), for every year we hold, like PM10. Copy notes it's
   CARB's estimate derived from total PM.
4. CARB's `CANC_SCORE` / `CHRON_SCORE` / `ACUTE_SCORE` are used in the import audit to
   check our reverse-engineered toxic weights (rank agreement), not stored for display.
5. Acute hazard-weighted toxics in the picker beside cancer and chronic, from the
   existing `ToxicPollutant.acute_weight`.

Dropped from the first draft: the 2020 year gate and Total PM fallback, and the
oil & gas history field (the endpoint covers every year we hold).

## Non-goals

- Facility NH3 (already imported via the toxics feed, `ToxicEmission` kind `precursor`).
- Vehicle (mobile-source) emissions and state legislative districts: separate projects.
- Showing CARB's risk scores.

## Approaches

- **Chosen: per-facility calls to the map's popup endpoint**, throttled, into the
  existing record. Same key and host we already use for facility points; one column added.
- NEI facility PM25-PRI: every third year, fewer facilities, EPA's own keys. Fallback
  only if CARB pulls the files.
- Estimating PM2.5 ourselves from PM with size profiles: duplicates CARB's work, worse.

## Left to the builder

Where the audit check lives (`audit.py`), how fetch progress is recorded for resuming,
deploy steps (go in the PR description; the first prod run is a long one-off dyno or a
local run against prod data, Derek decides).
