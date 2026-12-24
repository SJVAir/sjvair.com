# Methane plumes for API clients: design and plan

Status: approved by the user on 2026-12-23.

## Why

monitor-map gets a methane layer: each recent Carbon Mapper source as a dot coloured by sector, its
newest plume image on the map, a popup with the rate and date, the Carbon Mapper credit and a link to the
Facility Emissions explorer. Clients read labels, colours, credit, links and rules from the server, and
today the server sends none of these for methane. The Facility Emissions explorer and the dairy map must
not change.

## Decided by the user

- Only sources whose newest plume was flown in the last 12 months. The window is a server setting. The
  short window is meant to send people to the explorer for the history.
- The newest plume per source only; no stepping through older ones outside the explorer.
- The explorer link stays, although the explorer's pages need an account (`EXPLORER_LOGIN_REQUIRED`): a
  signed-out visitor reaches `/tools/` first and continues to the page after signing in.
- The newest plume's own rate is sent as well as the source's. Both are already stored; there is no
  database change.

## `GET /api/2.0/emissions/methane/recent/`

- The features of `methane/geojson/`, kept to sources whose newest plume's `observed_at` falls on or after
  the Pacific date `METHANE_RECENT_MONTHS` months ago (default 12, from the environment).
- Same filters: `region`, or `lat`/`lng`/`radius`, with `buffer`; and `sector`, repeated or a comma list. An unknown
  sector is a 400. 404 before any import, as on `geojson/`.
- `properties`: `{sources, imported}`, with `sources` the number of features returned.
- `plume`: `{image_url, bbox, date, rate, unc, rate_text}`, the plume's own figures. The feature's `rate`,
  `unc` and `rate_text` stay the source's. A newest plume with no stored image has `image_url: null`, so
  the source keeps its dot.
- `image_url` is absolute: S3's already is, and a relative media URL gets the request's origin.
- The encoded body is cached 24 h, keyed by the methane generation, origin, window and Pacific date.
  Sent `public, max-age=3600`; errors `no-cache`.

## `GET /api/2.0/emissions/meta/`

The emissions dataset's `meta_url`. `{data: {methane: {...}}}`, so facility metadata can be added beside it.

- `groups`: `[{key, label, color, order}]`. `key` is a feature's `group`, permanent. The labels are the
  explorer's sector filter's. Not a `scale`: the entry type is a rate, and the groups aren't its levels.
- `attribution`: `{text, url, license, license_url}`, from `MethaneSource`.
- `recent`: `{months, label}`; the label follows the setting.
- `links` and `link_params`, filled as in `pesticides/meta/`:
  - `source_area`: the Methane tab for 1 mile around a point, with `lat` and `lng` from the feature's
    geometry. It lists the source and steps through its plumes. All 727 local sources appear on their own.
  - `methane_page`: the whole Valley's Methane tab, with `sector` from the feature's `group`.
- `public, max-age=3600`.

## Colours

The four sector colours move from `methane-overlay.js` to `camp/apps/emissions/methane.py`. The explorer's
maps receive them as a `data-methane-colors` attribute. Values and appearance are unchanged.

## Approaches considered

- `?recent=1` on `methane/geojson/`: one URL would return two kinds of image URL under two cache rules.
- Absolute image URLs on `geojson/` too: changes the explorer's response on the local stack.
- A county link: a feature has no county id, and the `?county=` redirect drops the sector.

## Not built

- Overlapping plume images. 17 pairs of production's 690 newest plumes overlap (same pass, overlapping
  crops), and no plume is the newest for two sources.
- S3's CORS settings are unchanged: they allow sjvair.com, which is where monitor-map runs.

## Plan

Each step starts with a test that fails on the code before it.

1. **Pin:** exact `geojson/` and `plumes/` bodies from the base code, before any other change.
2. **Recent:** `METHANE_RECENT_MONTHS`; `methane.recent_cutoff()`, `methane.recent_collection(origin)`;
   `MethaneRecent` in `camp/api/v2/emissions/methane.py`. Tests: the window's edge, expiry overnight, the
   setting, a newest plume without an image, an older plume in the window behind a newer one, filters,
   unknown sector, 404, per-host URLs, S3-style URLs untouched, cache after an import.
3. **Meta:** `methane.GROUPS` as the one list of labels and colours, `camp/apps/emissions/links.py`,
   `camp/api/v2/emissions/meta.py`, the catalog's `meta_url`. Tests: the shape, singular and plural
   window labels, and that filled links open the page showing the source.
4. **Colours:** `data-methane-colors` and the overlay script. Test: the attribute on every map with the
   overlay. Browser comparison of the facility and dairy maps.
5. **Docs:** `CLAUDE.md`'s endpoints; then the docs move (`DEFERRED.md`, `CLAUDE.md`'s order, lessons and
   rules) in its own commits.
6. Review, the full suite, the PR into `main`.
