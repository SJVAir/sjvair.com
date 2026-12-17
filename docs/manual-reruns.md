# Manual re-runs

Data imports and upkeep jobs that nobody runs for us. If an import is not here, a scheduled Huey task already does it. The one repair that is also manual, `repair_summaries` after a missed nightly rollup, is in the last section.

Run on Heroku as `heroku run -a <app> -- python manage.py <command>`. For long jobs use `heroku run:detached -a <app> -- ...` so a dropped connection does not kill them. Cadences marked "check" were read off help text or URLs, not confirmed against the source.

## Table

| Job | Command | When | Where it runs | Notes |
|---|---|---|---|---|
| **BEFORE IT EXPIRES** | | | | |
| NASA Earthdata token (TEMPO) | `renew_earthdata_token` | Every 60 days; reminder email at 10 days or less left | Interactive `heroku run` (prompts) | TEMPO ingest fails (401) once it lapses |
| **YEARLY** | | | | |
| CARB facility PM2.5 | `import_pollution_map` | After CARB posts a new Pollution Mapping Tool release | Detached dyno, ~2.75 h | After `import_ceidars`. PM2.5 becomes the default only after a full run finishes; check `audit_emissions_imports`. Ends by filling empties from CARB's bulk files |
| CEIDARS facilities | `import_ceidars --year YYYY` | When CARB posts a new inventory year | Detached dyno | Run first; others build on it |
| Toxic contaminants per facility | `import_toxics --year YYYY` | Same year as CEIDARS | Detached dyno | After `import_ceidars` |
| County inventory (CEPAM) | `import_cepam --year YYYY` | Same year as CEIDARS | Detached dyno | Accepts a range, e.g. 2010-2024 |
| GHG reporters (EPA) | `import_ghgrp --year YYYY` | When EPA publishes a new reporting year | Detached dyno, ~350 requests | Check month with EPA |
| Mandatory GHG workbook (CARB) | `import_mrr --year YYYY --url <file>` | Each November, when CARB posts it | Detached dyno | CARB changes the URL yearly |
| Pesticide use (PUR) | `import_pur --year YYYY` | When CDPR publishes a year (check) | Detached dyno | Start of the pesticide chain, see below |
| Population (ACS) | `import_population --year YYYY` | When a new ACS 5-year release lands | Detached dyno | Needs `CENSUS_API_KEY`; code pins `ACS_YEAR` |
| **FEW TIMES A YEAR / UNKNOWN** | | | | |
| Dairy digester grants | `import_ddrdp` | When CDFA updates its PDF (a few times a year) | Detached dyno | Prints unmatched projects; extend the crosswalk |
| Dairy database (CADD) | `import_cadd --url <file> --cadd-version <v>` | Unknown: check source | Detached dyno | CARB changes the URL per version |
| OEHHA health values | `import_health_values --url` | Unknown: check source | Local or dyno | Recomputes toxic weights |
| Schools and child care | `import_locations` (or `import_schools`) | Unknown: check source (data.ca.gov) | Detached dyno | Districts must exist before public schools |
| **EVERY FEW YEARS** | | | | |
| NEI ammonia (EPA) | `import_nei --year YYYY` | EPA publishes every 3 years | Detached dyno | 2023 is the current one |
| CalEnviroScreen | `import_ces5` (was `import_ces4`) | When OEHHA releases a new version | Detached dyno | CES5 is current |
| Census boundaries | `import_census_tracts`, `import_zipcodes` | New decennial/TIGER vintage | Detached dyno | Currently 2010 and 2020 tracts, 2020 ZCTA |
| District boundaries | `import_congressional_districts`, `import_state_assembly`, `import_state_senate` | After redistricting (decennial census) | Detached dyno | Currently 2020-era maps |
| **ONCE PER ENVIRONMENT** | | | | |
| Region boundaries | See the last section | New environment, or boundaries change | Detached dyno | Idempotent |
| Forecast zones | `import_forecast_zones` | Once, after `import_counties` | Detached dyno | See CLAUDE.md |
| Map publish switch | `loaddata default-calibrations.yaml` | Whenever the fixture changes | Detached dyno | See CLAUDE.md |

## Details

### Earthdata token (TEMPO)

```
heroku run -a <app> -- python manage.py renew_earthdata_token
```

- Prompts for the Earthdata username and password. It must be an interactive `heroku run`. Do not use `run:detached`.
- Tokens last 60 days (from the 2026-07-12 token renewal design doc). NASA allows only 2 tokens; the command revokes the old one first.
- `check_earthdata_token_expiry` runs Mondays 09:00 UTC. It emails `TEMPO_ALERT_EMAILS` when 10 days or less are left, then each Monday until you renew. So expect up to two emails.
- Prints the new expiry date. Put the next renewal in the calendar anyway.

### CARB facility PM2.5 (`import_pollution_map`)

- Once a year, after CARB publishes a new Pollution Mapping Tool release (report prefix changes, e.g. a24 to a25). The command reads the highest active release off the map page, retrying like a facility fetch. If it still cannot, it stops and asks for `--report aNN_cei_facems_geoid`. It refuses a release older than one with facilities holding its rows (a plain `R` mark); `failed:` and `empty:` marks of a newer release, say from a mistyped `--report`, don't count.
- Run after `import_ceidars` for the same year. It only fills facilities we already hold. Run it again after a later `import_ceidars` adds a year: the import unmarks a facility when it adds a record, so the bare command fetches just those.
- About 9,900 facilities at 1 request per second, so about 2.75 hours.

```
heroku run:detached -a <app> -- python manage.py import_pollution_map
heroku run -a <app> -- python manage.py audit_emissions_imports
```

- Each facility is marked for the release R in `pollution_map_report`: `R` (CARB's rows written), `empty:R` (CARB answered with a header only; values the facility already has are kept), `bulk:R` (an empty answer filled from the map's bulk files, see below), or `failed:R` (a 4xx, an unreadable body, a 5xx or timeout after the retries, or values that would not save; nothing written).
- Resumable: run the same command again. It skips `R`, `empty:R` and `bulk:R` facilities and fetches the rest, the `failed:R` ones last.
- One stop rule: 25 facilities in a row with no data (empty or failed) stop the run; rows reset the count. When the stop fires, the `empty:R` facilities of that streak become `failed:R` (CARB may have been failing in disguise), so the next run retries them. A facility that was already `failed:R` when the run began and answers empty is marked `empty:R` (confirmed empty twice) and counts toward nothing. One that fails again does not count toward the stop either, but 25 of those in a row end the retry queue: the run stops fetching, prints how many it left untried, and finishes normally (stamp written; not complete if more than 10 are still `failed:R`). The retry queue is shuffled, so each run tries different ones. A facility already marked `R` or `empty:R` that fails during a `--refresh` keeps its mark (the failure is still reported). Run it again to resume.
- PM2.5 becomes the explorer's default for a year only after a run over every facility (no `--limit` or `--facility`) leaves nothing unfetched but at most 10 `failed:R` facilities, the run's newest PM2.5 year reaches that year (stamped as `last_year`), and the year has PM2.5. A new year stays on NOx until then.
- `audit_emissions_imports` counts the marks: OK once a complete run is stamped, nothing is unfetched and at most 10 failed (the first 10 listed). It reports on the newest release any facility mark names, even if that run was stopped. PARTIAL (run the bare command) otherwise. If more than 5% of the answers were empty it asks you to run `--bulk` first when nothing has been filled from the bulk files, else to check a few of them at CARB: CARB may have answered empty in error, and `--refresh` fetches everything again.
- Bulk files: the per-facility endpoint answers header-only for some facilities the map does show, because the map serves them from two bulk files (`aNN_facemsall<date>.txt` for GHG reporters, `aNN_facemsone_oilgastable.txt` for oil and gas). A full crawl ends by filling its `empty:R` facilities from those files. A year is filled only where the file's PM total matches our CEIDARS PM (within 1%), because the oil/gas table is sometimes a slice of a facility. A facility with at least one matched year is marked `bulk:R`; the rest stay `empty:R`. A bulk download failure at the end of a crawl is a warning; the crawl still stamps (`bulk_filled` in its notes). To fill without recrawling (seconds; the audit suggests this when nothing has been filled yet):

```
heroku run -a <app> -- python manage.py import_pollution_map --bulk
```

- Flags: `--bulk` (only the bulk step; not with `--limit`, `--facility` or `--refresh`), `--pause SECONDS` (default 1.0), `--refresh` (refetch all), `--limit N` (0 fetches nothing), `--facility <sqid>` (repeatable), `--report NAME` (the release, when the map page cannot be read).

### Emissions order

`import_ceidars` first, then `import_toxics`, `import_pollution_map`, `import_cepam`. Everything else in the emissions group is independent. Run `audit_emissions_imports` afterwards: read-only, shows each step's status and the command for anything missing.

### Pesticides order

Follow the "Pesticide Data Import" section in `CLAUDE.md` (`import_pur`, then `import_comptox` phases, `import_prop65`, `import_carbtac`). Not repeated here.

- When the flagged lists change (`import_prop65`, `import_carbtac`, `import_comptox --phase hazard`, `import_restricted_materials`), also run `rebuild_pesticide_rollup --all`.
- `import_prop65` needs a hand-downloaded CSV (the site blocks servers).
- Check with `audit_pesticides_imports` (read-only).

### Once per environment

Counties first, since later steps need them.

```
import_counties
import_cities
import_zipcodes
import_census_tracts
import_school_districts   (import_schools does districts, then schools)
import_air_districts
import_ab617_communities
import_urban_areas
import_protected_areas
import_land_use
import_mtrs
import_forecast_zones     (after counties; see CLAUDE.md "SJVAPCD Forecast Setup")
```

Then `import_locations` for schools and child care, and `import_population` (needs `CENSUS_API_KEY`).

### Automatic, for reference

Easy to mistake for manual: `import_icis_air` (Mondays), `import_wells` (Sundays), `import_carbon_mapper` (4th of the month), `import_calheatscore`, `import_hms`, `import_tempo` and `fetch_forecasts`, `fetch_spraydays`. Their commands exist for backfills only.

### After a missed nightly summary rollup

Not a scheduled retry: when a nightly summaries rollup is missed, run `repair_summaries` for the affected monitors or regions. It is always scoped and has a `--dry-run`. The steps and flags are in `CLAUDE.md`, under "`repair_summaries`".
