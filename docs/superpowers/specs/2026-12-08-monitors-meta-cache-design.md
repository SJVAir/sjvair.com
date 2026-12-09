# Cache `monitors/meta/` (server and browser)

## Why

The web widget is about to call `GET /api/2.0/monitors/meta/` on every page load, and it is
embedded on a school district's home page that runs on several thousand computers. The dashboard,
monitor-map and the mobile app read the endpoint too. Today every request runs about 36 SQL queries
(an estimate to confirm on the stack), and the response has no `Cache-Control` header, so browsers
can't reuse it.

## Goals

- Cache the response on the server, so a hit runs no SQL.
- Let browsers and shared caches reuse it for an hour.
- Keep the body byte-for-byte the same as today's for every request. Only headers change.

## Non-goals and anti-goals

- No change to the payload's shape or values, and no changes to other endpoints.
- Not acceptable: one host's `school_guidelines.source.url` served to a request made to another
  host, or an admin edit to `DefaultCalibration` left showing on the server after it's saved.

## Decisions (the user's)

- Base: `origin/main`.
- **Browsers may show an admin edit up to an hour late.** This was accepted on purpose and must be
  documented (see Documentation).

## Design

`MonitorMetaEndpoint` uses `CachedEndpointMixin`:

- `cache_timeout = 86400`, `cache_key_version = 1`, `cache_encoded = True` (serve the stored
  body as-is).
- **The host goes in the cache key.** `school_guidelines.source.url` is built with
  `request.build_absolute_uri`. The key adds `request.get_host()`, so a host's URL only ever goes
  back to that host (www, the bare domain, the Heroku app host, the dashboard's Vite proxy). A
  Django test client host and a real host can't share an entry.
- **Invalidation:** `post_save` and `post_delete` receivers on `DefaultCalibration` clear the meta
  cache. `loaddata` sends `post_save`, so reloading the fixture clears it as well.
  `QuerySet.update()` and raw SQL don't send signals; the 24 h timeout bounds those. The host makes
  the keys per host, so invalidation can't delete one key. It moves a generation number stored in
  the cache, which is part of every meta key: one write retires every host's entry. A missing
  generation (cache restart, eviction) starts a new one, which only means a miss.
- **Also in the key (added while planning):** the deploy's `COMMIT_HASH`, so a deploy that changes
  scales or labels never serves the old body from a day-old entry, and `DEFAULT_POLLUTANT`. The
  query string is left out: the endpoint takes no parameters, so `?foo=1` shares the entry.
- **From the review:** the bump runs on commit (`transaction.on_commit`), so a request between the
  save and the commit can't cache the old rows under the new version; and the key carries the
  request's language, since labels and guidelines are lazy translations (none translated today).
- **Browser:** every 200 (hit or miss) is sent `Cache-Control: public, max-age=3600`.
- **Fewer queries on a miss (builder's call):** the per-pair `get_default_calibration` calls read
  from one `DefaultCalibration` query made per request, not one query per pair. Same values; the
  fallback to the first processor of the default stage is unchanged.

## Documentation

The hour's browser delay and its reason (thousands of widget clients load the endpoint; a
`DefaultCalibration` edit is rare) go in:

- the `Metadata Endpoints` section of `CLAUDE.md` (where the endpoint's behaviour is recorded),
- a comment on the endpoint's `Cache-Control` line,
- the PR description.

## Testing

Found while building: the base body isn't byte-stable between processes. `data.entries` follows
`BaseEntry.get_subclasses()`, a set of classes, so its key order varies per process (values
identical). The byte pin is exact except for that order.

- **Byte pin:** capture the body from the base code into a test fixture before any change, assert
  the new code returns the same bytes on a miss and on a hit, and prove the pin by restoring the
  base file (the test must still pass) and by changing one value (it must fail).
- Hit runs 0 queries; a miss runs a fixed small number (`assertNumQueries`).
- Two hosts get their own URLs; saving or deleting a `DefaultCalibration` makes the next
  request a miss with the new value; `Cache-Control` is on hits and misses.
- Before/after on the local stack: queries and time per request, cold and cached.

## Production

No migration. Deploying with `cache_key_version = 1` starts new keys; nothing to clear.
