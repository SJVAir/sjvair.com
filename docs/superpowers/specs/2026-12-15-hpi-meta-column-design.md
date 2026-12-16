# HPI meta: each field's tract-record column — design and plan

Status: the user decided the change itself on 2026-12-15 (meta's fields gain the column; no
migration, no database change). This note is for their yes before building.

## Why

The dashboard's Neighborhood profile and Ranked tracts widgets read whole tract records from
`hpi/3.0/<tract>/` and `hpi/3.0/`. Those records are keyed by the model's column names (`leb`,
`leb_p`, `insurance`, `clean_enviro`, …); meta and the dashboard name fields by entry type id
(`hpi-life-expectancy`, `hpi-healthcare-access`, …). The server already links the two
(`HPIField.model_field` in `camp/apps/hpi/fields.py`; `values/` reads columns through it), but meta
doesn't send the link, so a client would have to hardcode it. Metadata is the source of truth.

## What changes

- `HPI3Meta.get` (`camp/api/v2/hpi/endpoints.py`): every entry of `fields` gains
  `'column': f.model_field`, the key of the field's value in a list or detail tract record. A field
  with `percentile: true` has its percentile at `<column>_p`. The endpoint docstring and the HPI
  section of `CLAUDE.md` say so.
- Additive: no existing key changes. The catalog (`camp/api/v2/meta/catalog.py`) is untouched, and
  so is every file of the open PR #373 (its one `CLAUDE.md` hunk is in the Catalog bullet, far from
  the HPI section edited here).
- Cache: the meta endpoint has no server-side cache (it builds the reply in code each request and
  sends only `Cache-Control: public, max-age=3600`), so there is no cache version to bump. Clients
  may see the old reply for up to an hour.
- Production: no deploy step (no migration, cache change or backfill). It rides the same production
  promotion as #370 and #372.

## Tests (`camp/api/v2/hpi/tests.py`)

- For every field in meta: `column` equals the `HPI_FIELDS` entry's `model_field`, `column` is a key
  of a serialized tract record (`HPI3Serializer`, from the `hpi` fixture through the detail
  endpoint), and `<column>_p` is too when `percentile` is true.
- Check it can fail: point one field's `model_field` at a name the record doesn't carry and confirm
  the test fails, then restore it.

## Plan

1. Worktree `.worktrees/hpi-meta-column`, branch `feature/hpi-meta-column` from `origin/main`
   (5cdc4a38). Done.
2. Write the test; run it on the current code (fails: no `column` key).
3. Add `column` to meta, the docstring and `CLAUDE.md`; run the test (passes), the failure check,
   then the HPI tests and the full suite in a throwaway container (off :40–:50).
4. Push and open the PR into `main`; tell coordinator and dashboard-hpi-2 the number.
