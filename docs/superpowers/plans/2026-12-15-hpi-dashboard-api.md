# HPI for the dashboard (server) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Describe #365's Healthy Places Index to clients: a catalog dataset `hpi`, `hpi/3.0/meta/`,
`hpi/3.0/values/?field=`, and a friendly `name` on HPI tract rows.

**Architecture:** One data module (`camp/apps/hpi/fields.py`) lists every field once; the catalog,
the meta endpoint, the scales and the values endpoint all read it. Two new endpoints sit beside
#365's in `camp/api/v2/hpi/`. Tract names come from one helper that builds a county map per
request.

**Tech Stack:** Django, django-resticus, PostGIS, pytest under `podman`.

**Spec:** `docs/superpowers/specs/2026-12-15-hpi-dashboard-api-design.md` (this branch). Overall
design: data-dashboard's `docs/superpowers/specs/2026-12-15-hpi-design.md`.

## Global Constraints

- Branch `feature/hpi-dashboard` from `origin/feature/hpi` (#365); worktree
  `/home/alex/workspace/sjvair/sjvair.com/.worktrees/hpi-dashboard`. PR base `feature/hpi`; never
  merged while that's its base. Don't push to `feature/hpi` or comment on #365.
- Test command (typed in full; `podman-compose` doesn't work from a worktree; copy `.env.test` from
  the main checkout into the worktree first):
  `podman run --rm --network sjvaircom_sjvair-net --env-file .env.test -e BAM_MIRROR_ENABLED=0 -e TWILIO_AUTH_TOKEN=test-token -v /home/alex/workspace/sjvair/sjvair.com/.worktrees/hpi-dashboard:/app:z -w /app sjvair-com-test:latest pytest <path> -v`
  One harmless "fatal: not a git repository" line is expected. The shared test image is about two
  weeks old and fails 20 tests on `main` (older Huey): compare any full-suite failure with the base
  branch before blaming this work. Don't rebuild the image without asking.
- Per task: run only the touched test files. The full suite once at the end.
- No `git stash` (the stash is shared across sessions and worktrees). Never `git checkout` a file
  with uncommitted edits.
- No writes to the shared dev database, no migrations, imports or container restarts, and nothing
  heavy at :40–:50. Running #365's migration and `import_hpi` on the shared DB needs the
  coordinator's OK; a private throwaway container needs none.
- The Pesticides and Facility Emissions explorers must not change behaviour: touch no code they use.
- Ids (`hpi-*`, scale level keys `0-20` …) are permanent: copy them exactly from the spec's tables.
- No Claude or AI attribution in commits, PRs or docs. Commit messages in the repo's style
  (`feat(hpi): …`, `docs: …`).
- Every label and text is a lazy translation (`gettext_lazy`) and is turned into `str` when
  serialized.

## Review Focus

1. **`3.0/meta/` and `3.0/values/` shadowed by `3.0/<str:tract>/`.** A request to `meta/` must not
   reach the detail endpoint as tract "meta". Routes go before the tract route; Task 3 and Task 6
   test the response, not only `reverse()`.
2. **A field name that isn't an HPI entry type** (`?field=pm25`, `?field=hpi`, none at all) returns
   400 naming `field`, never 500 or an empty 200 (Task 6).
3. **A tract whose boundary metadata has no `namelsad`, or whose county isn't imported** still gets
   a name (the region's `name`), never a 500 or `None` (Task 5).
4. **Lazy translation objects reaching the JSON encoder** (labels, texts, scale labels): every
   meta value is a plain `str` (Task 3 asserts `json.dumps` of the payload works and types are `str`).
5. **N+1 queries** on the list, detail and values endpoints once names are added: query counts
   don't grow with rows (Tasks 5 and 6).

---

### Task 1: The field list (`camp/apps/hpi/fields.py`)

**Files:**
- Create: `camp/apps/hpi/fields.py`
- Test: `camp/apps/hpi/tests/test_fields.py`

**Interfaces:**
- Produces:
  - `@dataclass(frozen=True) class HPIField: id: str; label: str; units: str; model_field: str;
    group: str; role: Literal['overall', 'policy-area', 'indicator', 'context']; format:
    Literal['percent', 'number', 'currency']; precision: int; percentile: bool; healthier:
    Literal['higher', 'lower'] | None; source: str; summary: str; description: str; link: str | None;
    weight: float | None = None`
  - `HPI_FIELDS: tuple[HPIField, ...]` in the spec's table order (overall, policy areas in weight
    order, indicators grouped by area in that order, context).
  - `FIELDS_BY_ID: dict[str, HPIField]`
  - `GROUPS: tuple[dict, ...]`: `{'key', 'label', 'entry_type' (policy areas only), 'weight'
    (policy areas only), 'entry_types': [ids]}`; keys `overall`, the 8 area keys
    (`economic`, `education`, `social`, `transportation`, `housing`, `healthcare-access`,
    `clean-environment`, `neighborhood`), `context` (label "About the people").
  - `TEXTS: dict` (`percentile`, `quartile` {1..4}, `not_scored`, `not_covered`, `no_value`,
    `estimates`) and `ATTRIBUTION: dict` (`credit`, `citation`, `copyright`, `license`, `url`,
    `logo: None`), `VERSION = '3.0'`, `VINTAGE = {'data_years': '2015–2019', 'published': 2022,
    'tract_year': 2020}`. Texts exactly as the spec words them; `copyright` is the 2020 notice from
    `datafiles/hpi/README.md`, verbatim.

- [ ] **Step 1: Write the failing tests**

```python
class HPIFieldsTests(TestCase):
    def test_ids_unique_and_prefixed(self):
        ids = [f.id for f in HPI_FIELDS]
        assert len(ids) == len(set(ids)) == 43
        assert all(i.startswith('hpi-') for i in ids)

    def test_every_model_field_exists(self):
        names = {f.name for f in HPI3._meta.get_fields()}
        assert all(f.model_field in names for f in HPI_FIELDS)

    def test_roles(self):
        roles = Counter(f.role for f in HPI_FIELDS)
        assert roles == {'overall': 2, 'policy-area': 8, 'indicator': 23, 'context': 10}

    def test_percentile_only_off_for_context(self):
        assert all(f.percentile == (f.role != 'context') for f in HPI_FIELDS)
        # every non-context field has a `<model_field>_p` column
        names = {f.name for f in HPI3._meta.get_fields()}
        assert all(f'{f.model_field}_p' in names for f in HPI_FIELDS if f.percentile)

    def test_groups_cover_every_field_once(self):
        listed = [i for g in GROUPS for i in g['entry_types']]
        assert sorted(listed) == sorted(FIELDS_BY_ID)

    def test_weights(self):
        weights = {g['key']: g['weight'] for g in GROUPS if 'weight' in g}
        assert weights == {'economic': 0.35, 'education': 0.18, 'social': 0.13,
                           'transportation': 0.13, 'housing': 0.053, 'healthcare-access': 0.053,
                           'clean-environment': 0.052, 'neighborhood': 0.052}

    def test_spot_checks(self):
        assert FIELDS_BY_ID['hpi-healthcare-access'].model_field == 'insurance'
        assert FIELDS_BY_ID['hpi-insured-adults'].model_field == 'insured'
        assert FIELDS_BY_ID['hpi-pm25'].healthier == 'lower'
        assert FIELDS_BY_ID['hpi-pm25'].units == 'µg/m³'
        assert FIELDS_BY_ID['hpi-group-quarters'].format == 'percent'
        assert FIELDS_BY_ID['hpi-population'].link is None
```

`life expectancy`'s percentile column is `leb_p`; the context `hpi-group-quarters` maps to
`pct_group_quarters`.

- [ ] **Step 2: Run them:** the test command with `camp/apps/hpi/tests/test_fields.py`. Expected:
  fails on import (`camp.apps.hpi.fields` doesn't exist).
- [ ] **Step 3: Write `fields.py`** from the spec's tables and texts. Links: policy areas
  `https://policies.healthyplacesindex.org/<area>`; indicators the policy site's pages (slugs as
  the site has them, e.g. `economic/employed`, `education/bachelor's-education`,
  `clean-environment/fine-particulate-matter-(pm2.5)`, `clean-environment/safe-drinking-water`,
  `healthcare-access/insured-adults`, `housing/housing-habitability`,
  `housing/severely-cost-burdened-low-income-homeowners`,
  `housing/severely-cost-burdened-low-income-renters`, `neighborhood/retail-density`,
  `transportation/active-commuting`, `education/preschool-enrollment`,
  `education/high-school-enrollment`). Check every link once by hand (`curl -sL -o /dev/null -w
  '%{http_code}'`, expect 200 after redirects); drop any that isn't and note it for Task 7.
  Context fields' `source` is "As published with HPI 3.0".
- [ ] **Step 4: Run the tests again.** Expected: pass.
- [ ] **Step 5: Commit** `feat(hpi): one list of HPI fields, groups and texts`.

### Task 2: Scales (`camp/apps/hpi/scales.py`)

**Files:**
- Create: `camp/apps/hpi/scales.py`
- Test: `camp/apps/hpi/tests/test_scales.py`

**Interfaces:**
- Consumes: `HPI_FIELDS`, `FIELDS_BY_ID` (Task 1); `Scale`, `ScaleLevel` (`camp/utils/scales.py`).
- Produces: `get_hpi_scale(field: HPIField) -> Scale`; `get_hpi_scales() -> dict[str, Scale]`
  keyed by entry-type id; `SOURCE = {'name': 'California Healthy Places Index 3.0 (Public Health
  Alliance of Southern California)', 'url': 'https://www.healthyplacesindex.org/'}`.

- [ ] **Step 1: Write the failing tests**

```python
def test_one_scale_per_field_with_matching_id_and_label():
    scales = get_hpi_scales()
    assert list(scales) == [f.id for f in HPI_FIELDS]
    assert all(s.id == k and s.label == FIELDS_BY_ID[k].label for k, s in scales.items())

def test_percentile_template():
    s = get_hpi_scale(FIELDS_BY_ID['hpi-pm25'])
    assert s.units == 'percentile' and s.kind == 'range'
    assert [l.key for l in s.levels] == ['0-20', '20-40', '40-60', '60-80', '80-100']
    assert [l.color for l in s.levels] == ['#ffffcc', '#a1dab4', '#41b6c4', '#2c7fb8', '#253494']
    assert [(l.min, l.max) for l in s.levels] == [(0, 0.2), (0.2, 0.4), (0.4, 0.6), (0.6, 0.8), (0.8, None)]
    assert all(l.tier is None for l in s.levels)
    assert s.levels[0].label == 'Healthier than 0–20% of California tracts'

def test_share_and_population_templates():
    share = get_hpi_scale(FIELDS_BY_ID['hpi-white'])
    assert share.units == '%' and share.levels[-1].max is None
    assert [l.color for l in share.levels] == ['#f2f0f7', '#cbc9e2', '#9e9ac8', '#756bb1', '#54278f']
    pop = get_hpi_scale(FIELDS_BY_ID['hpi-population'])
    assert [l.key for l in pop.levels] == ['0-2500', '2500-4000', '4000-5500', '5500-7000', '7000+']
    assert [(l.min, l.max) for l in pop.levels][-1] == (7000, None)

def test_levels_contiguous():
    for s in get_hpi_scales().values():
        for a, b in zip(s.levels, s.levels[1:]):
            assert a.max == b.min
```

Share level labels: "0–20% of residents" … "80–100% of residents"; population: "Under 2,500
people", "2,500–4,000 people", "4,000–5,500 people", "5,500–7,000 people", "7,000 or more people".

- [ ] **Step 2: Run them.** Expected: fail on import.
- [ ] **Step 3: Write `scales.py`.**
- [ ] **Step 4: Run them.** Expected: pass.
- [ ] **Step 5: Commit** `feat(hpi): a scale per HPI field`.

### Task 3: `GET /api/2.0/hpi/3.0/meta/`

**Files:**
- Modify: `camp/api/v2/hpi/endpoints.py`, `camp/api/v2/hpi/urls.py`
- Modify: `camp/api/v2/hpi/tests.py`, `camp/api/v2/tests/test_openapi.py`

**Interfaces:**
- Consumes: Task 1's module constants, `get_hpi_scales()`.
- Produces: `HPI3Meta(generics.Endpoint)`, route `3.0/meta/` named `hpi3-meta`, **listed before**
  `3.0/<str:tract>/`. Body `{'data': {'version', 'vintage', 'attribution', 'groups', 'fields',
  'texts', 'scales'}}`; `fields[id]` = `{'role', 'group', 'format', 'precision', 'percentile',
  'healthier', 'source', 'summary', 'description', 'link'}` (`group` is the field's group key);
  `scales[id]` = `Scale.to_json()`. `Cache-Control: public, max-age=3600`, as `CalHeatScoreMeta`.

- [ ] **Step 1: Write the failing tests** (`HPI3MetaTests` in `camp/api/v2/hpi/tests.py`, through
  the test client so routing is exercised):

```python
def test_meta_routes_to_meta_not_a_tract(self):
    response = self.client.get(reverse('api:v2:hpi:hpi3-meta'))
    assert response.status_code == 200
    assert reverse('api:v2:hpi:hpi3-meta').endswith('/hpi/3.0/meta/')

def test_meta_covers_every_field(self):
    data = self.client.get(reverse('api:v2:hpi:hpi3-meta')).json()['data']
    assert list(data['fields']) == [f.id for f in HPI_FIELDS]
    assert list(data['scales']) == [f.id for f in HPI_FIELDS]
    assert data['fields']['hpi-pm25']['group'] == 'clean-environment'
    assert data['attribution']['logo'] is None
    assert '{date}' in data['attribution']['citation']
    assert '{percent}' in data['texts']['percentile']

def test_meta_is_plain_json(self):
    response = endpoints.HPI3Meta.as_view()(RequestFactory().get('/'))
    payload = get_response_data(response)
    json.dumps(payload)  # no lazy objects
    assert isinstance(payload['data']['fields']['hpi-score']['summary'], str)
    assert response['Cache-Control'] == 'public, max-age=3600'
```

In `test_openapi.py`, extend `test_hpi3_paths_are_documented` with `hpi/3.0/meta/`.
- [ ] **Step 2: Run** both files. Expected: the new tests fail (no route).
- [ ] **Step 3: Write `HPI3Meta` and the route.**
- [ ] **Step 4: Run** both files. Expected: pass.
- [ ] **Step 5: Commit** `feat(hpi): hpi/3.0/meta/ describes every field`.

### Task 4: Catalog dataset `hpi`

**Files:**
- Modify: `camp/api/v2/meta/catalog.py` (the `DATASETS` dict, `DATASET_IDS`)
- Modify: `camp/api/v2/meta/tests/test_catalog.py`, `camp/api/v2/meta/tests/catalog_snapshot.json`
  (regenerated)

**Interfaces:**
- Consumes: `HPI_FIELDS` (Task 1), `get_hpi_scales` (Task 2); the route `api:v2:hpi:hpi3-meta`
  (Task 3).
- Produces: dataset `hpi` after `calenviroscreen` in `DATASET_IDS`.

- [ ] **Step 1: Update the tests:** `test_lists_every_domain` expects 12; `test_licenses_only_asserted_for_federal_works`
  becomes "licences asserted only for federal works and publisher-licensed data" with the set
  `{'hms-smoke', 'hms-fire', 'tempo', 'hpi'}`; add

```python
def test_hpi_dataset(self):
    ds = next(d for d in self.get()['datasets'] if d['id'] == 'hpi')
    assert ds['geographies'] == ['tract']
    assert ds['meta_url'] == reverse('api:v2:hpi:hpi3-meta')
    assert [e['id'] for e in ds['entry_types']] == [f.id for f in HPI_FIELDS]
    assert all(e['resolutions'] == [] and e['aggregate'] is None and e['kind'] == 'other'
               for e in ds['entry_types'])
    assert self.entry('hpi', 'hpi-pm25')['units'] == 'µg/m³'
    assert self.entry('hpi', 'hpi-pm25')['display']['precision'] == 1
```

and add `get_hpi_scales().values()` to `test_domain_scale_labels_match_catalog`'s list (its id-set
assertion gains the 43 ids).
- [ ] **Step 2: Run** `camp/api/v2/meta/tests/test_catalog.py`. Expected: the new and changed
  tests fail; `test_catalog_unchanged` still passes.
- [ ] **Step 3: Add the dataset** as the spec's code block shows, with
  `display={'precision': f.precision, 'chart': None, 'y_min': None}` per field.
- [ ] **Step 4: Regenerate the snapshot on purpose** (`-e WRITE_CATALOG_SNAPSHOT=1` on the test
  command), then check `git diff camp/api/v2/meta/tests/catalog_snapshot.json` shows **only** the
  added `hpi` dataset. Run the file again without the variable. Expected: all pass.
- [ ] **Step 5: Commit** `feat(hpi): list HPI in the dataset catalog`.

### Task 5: Tract names on HPI rows

**Files:**
- Create: `camp/apps/hpi/names.py`
- Modify: `camp/api/v2/hpi/serializers.py`, `camp/api/v2/hpi/endpoints.py` (`HPI3Mixin`)
- Test: `camp/apps/hpi/tests/test_names.py`, `camp/api/v2/hpi/tests.py`, `fixtures/hpi.yaml`
  (add a Fresno county region with boundary metadata `countyfp: '019'`, and `namelsad`/`countyfp`
  on one 2020 tract boundary; leave the other's metadata empty)

**Interfaces:**
- Produces: `county_names() -> dict[str, str]` (`countyfp` → county display name, e.g.
  `{'019': 'Fresno County'}`, one query; from county regions' current boundary `metadata`
  `countyfp` and `namelsad`); `tract_name(boundary: Boundary, counties: dict[str, str]) -> str`
  ("Census Tract 1, Fresno County"; `namelsad` alone if the county is unknown; `boundary.region.name`
  if `namelsad` is missing). The serializer adds `('name', …)` after `tract`; the mixin's
  queryset `select_related('boundary__region')` and the endpoint passes `counties` to the serializer
  context (or computes it once per request).

Check first how county boundaries store `countyfp` (`import_counties.py` lines ~70–75) and use what
is there.

- [ ] **Step 1: Write the failing tests**

```python
def test_tract_name_with_county(self):      # namelsad 'Census Tract 2.01', countyfp '019'
    assert tract_name(boundary, {'019': 'Fresno County'}) == 'Census Tract 2.01, Fresno County'
def test_tract_name_without_county(self):
    assert tract_name(boundary, {}) == 'Census Tract 2.01'
def test_tract_name_without_metadata(self):  # metadata {}
    assert tract_name(bare_boundary, {}) == bare_boundary.region.name
```

and in the endpoint tests: list and detail rows carry `name`; the list's query count is the same for
1 and 2 rows (`assertNumQueries` around two requests with a row removed in between).
- [ ] **Step 2: Run** both test files. Expected: fail.
- [ ] **Step 3: Write `names.py`, the serializer field and the queryset change.**
- [ ] **Step 4: Run** both files and the existing HPI tests. Expected: pass.
- [ ] **Step 5: Commit** `feat(hpi): friendly tract names on HPI rows`.

### Task 6: `GET /api/2.0/hpi/3.0/values/?field=`

**Files:**
- Modify: `camp/api/v2/hpi/endpoints.py`, `camp/api/v2/hpi/urls.py`, `camp/api/v2/hpi/tests.py`,
  `camp/api/v2/tests/test_openapi.py`

**Interfaces:**
- Consumes: `FIELDS_BY_ID` (Task 1), `county_names`/`tract_name` (Task 5).
- Produces: `HPI3Values(generics.Endpoint)`, route `3.0/values/` named `hpi3-values`, before the
  tract route. 2020 rows only (`boundary__version='2020'`), ordered by tract code; body as the
  spec's section 3, each tract object `{'name', 'value', 'percentile', 'scored'}` plus `quartile`
  and `least_healthy` for `hpi-score`. Reads only the needed columns (`values_list` /`only`).
  400 `{'error': ...}` naming `field` when it's missing or not in `FIELDS_BY_ID`.
  `Cache-Control: public, max-age=3600`.

- [ ] **Step 1: Write the failing tests** (through the test client):
  - `?field=hpi-score`: a scored tract has `value`, `percentile`, `quartile`, `least_healthy`, `name`;
    a fixture tract with null `hpi` has `scored: False` and nulls.
  - `?field=hpi-white`: `percentile` is `None` on every tract; no `quartile` key.
  - The 2010 fixture row's tract code is absent unless it also has a 2020 row (check by count).
  - `?field=pm25`, `?field=` and no `field`: 400 and the body mentions `field`.
  - `reverse('api:v2:hpi:hpi3-values')` responds 200 (not routed to detail).
  - Query count is the same for 1 and 2 rows.
  - OpenAPI: `hpi/3.0/values/` is documented.
- [ ] **Step 2: Run** the files. Expected: fail.
- [ ] **Step 3: Write `HPI3Values` and the route.**
- [ ] **Step 4: Run** the files. Expected: pass.
- [ ] **Step 5: Commit** `feat(hpi): hpi/3.0/values/ gives one field for every tract`.

### Task 7: Docs, full suite and a local look

**Files:**
- Modify: `CLAUDE.md` ("Healthy Places Index": the catalog entry, the two endpoints, the `name`
  field, the fields module as the one place to change a field; drop "No catalog entry yet"; and
  "Metadata Endpoints": add `hpi/3.0/meta/` to the domain meta list)
- Modify (data-dashboard, only if a link was dropped in Task 1):
  `/home/alex/workspace/sjvair/data-dashboard/.worktrees/hpi/DEFERRED.md`, a "sjvair.com" entry

- [ ] **Step 1: Update the docs.**
- [ ] **Step 2: Full suite** on a private throwaway Postgres (lesson: ~95 s, no shared DB), or the
  test command with `-n 4 --dist loadscope`; compare any failure with `origin/feature/hpi` before
  blaming this work. Expected: only the image's known failures.
- [ ] **Step 3: Local look** in a private throwaway container (the stack's `sjvaircom_web:latest`
  image, this worktree mounted, a private Postgres with `migrate` and `import_hpi` run there): fetch
  `meta/`, `values/?field=hpi-score` and a list page, and check the real 2020 data: 978 tracts,
  26 `scored: false`, names like "Census Tract 1, Fresno County". Stop the containers after.
- [ ] **Step 4: Commit** `docs: HPI catalog, meta and values in CLAUDE.md`, push.

The PR itself waits for the user's review of the ids and texts. Its description says plainly that
it adds `name` to #365's list and detail rows, and that production needs no step beyond #365's own.
