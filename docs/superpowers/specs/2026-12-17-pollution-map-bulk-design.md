# Pollution map bulk files — design (short)

Approved by Derek 2026-12-17.

## Why

CARB's per-facility endpoint (`json03.php`) answers header-only for 503 of our 9,926 facilities. Two full
crawls gave the same 503. The Pollution Mapping Tool serves many of them from two bulk files instead:

- `data/aNN_facemsall<YYYY_MM_DD><letter>.txt` (GHG reporters; e.g. `a24_facemsall2026_06_01a.txt`).
  Key: `GEOID` = `<YEAR>_<CO>_<AB>_<DIS>_<FACID>`; values `PM`, `PM2_5`, `CANC_SCORE`, `CHRON_SCORE`, `ACUTE_SCORE`.
- `data/aNN_facemsone_oilgastable.txt` (oil and gas). Key: `YEAR`, `CO`, `AB`, `DIS`, `FACID`;
  values `PMT`, `PM2_5T`, and the same score columns.

256 of the 503 empties are in at least one file; ~199 have a year whose PM total matches ours.

## Findings that shape the design

- The oil/gas table is often a slice of a facility (one: total PM 480 t, oil/gas row 0.025 t). Neither file can
  be trusted blindly. Our CEIDARS `EmissionsRecord.pm` is the referee: a bulk row is used for a year only when its
  PM total matches `record.pm` within the crawl's existing tolerance (1%, floor 0.0005).
- facemsall repeats a geoid-year once per GHG reporter (233 cases); usually identical, sometimes different.
  Pick the candidate whose PM total matches.
- facemsall rows with a blank FACID (GEOID ending in `_`) have no key; skip them.
- The map page references every old release; pick the newest dated facemsall for the current release prefix
  (`a24` from `a24_cei_facems_geoid`), ignoring commented-out lines, and `aNN_facemsone_oilgastable.txt`.

## Design

1. `import_pollution_map --bulk`: downloads both files and fills facilities marked `empty:R` or `bulk:R`
   for the current release R. No crawl. A download failure is a CommandError.
2. A full crawl (no `--limit`/`--facility`) that finishes its loop runs the same step before stamping.
   A download failure there is a warning; the crawl still stamps.
3. Per facility, per `EmissionsRecord` year: candidates are facemsall rows then oil/gas rows for that geoid-year;
   use the first whose PM total matches `record.pm`. `record.pm` None → skip the year. Matched years get
   `pm25` and the three CARB scores; other years are left untouched.
4. A facility with at least one matched year is marked `bulk:R` (done). One with none keeps `empty:R`
   (a `bulk:R` facility that now matches nothing is set back to `empty:R`, values left as they are).
5. Audit: `bulk:R` counts as fetched-with-values and is shown separately
   ("9,419 with rows, 199 from bulk files, 304 empty"); the empty share uses only `empty:R`.
6. `--bulk` alone writes no SourceImport; it clears the emissions caches when it fills anything.
   The crawl's stamp notes gain `bulk_filled`.
7. `docs/manual-reruns.md` documents `--bulk` and the `bulk:R` mark.

## Not in scope

Facilities in neither file (~247) stay `empty:R`. NH3 and other bulk columns are not imported.
