# HPI for the dashboard: catalog, meta, values and tract names — design

Status: the user approved the entry type ids and the field texts on 2026-12-15. #365 (`feature/hpi`, dmpayton) merged into `main` on 2026-12-15 (merge 07fc5f6e), so branch
`feature/hpi-dashboard` is rebased on `main` and its PR targets `main` directly.

The overall design, approved by the user on 2026-12-15, is data-dashboard's
`docs/superpowers/specs/2026-12-15-hpi-design.md`. This is its server half.

## What changes

All additive. #365's model, importer, list and detail endpoints keep their behaviour; its list and
detail rows gain one field (`name`). CalEnviroScreen, the Pesticides and Facility Emissions explorers
and every other endpoint are untouched. No migration, no backfill, no new task.

1. A catalog dataset `hpi` in `camp/api/v2/meta/catalog.py`.
2. `GET /api/2.0/hpi/3.0/meta/`.
3. `GET /api/2.0/hpi/3.0/values/?field=<entry type>`.
4. `name` on #365's list and detail rows: "Census Tract 1, Fresno County".

## Facts this rests on (HPI 3.0 technical report, 2022; #365's README; the 2020 CSV)

- HPI ranks 7,790 California tracts (2010 boundaries) on 23 indicators in 8 policy action areas.
  Each indicator is z-scored with higher = more advantage (the clean environment indicators and the
  two cost-burden indicators are flipped first); a domain score is the mean of its indicators'
  z-scores; the HPI score is the weighted sum of domain scores. **Percentile 0 is the least healthy
  conditions, 1 the healthiest** (#365 stores 0–1). Quartile 1 is percentiles [0, 25] ("least
  healthy"), 4 is (75, 100].
- Domain weights (Table 6): Economic 0.35, Education 0.18, Social 0.13, Transportation 0.13,
  Housing 0.053, Healthcare access 0.053, Clean environment 0.052, Neighborhood 0.052.
- Tracts are scored only with population ≥ 1,500 **and** group quarters < 50% (ACS 2015–2019).
- Life expectancy at birth: CDC USALEEP (2010–2015), used to choose and weight conditions; not part
  of the score.
- The 2020 file is PHASoCal's crosswalk of the same data onto 2020 tracts. The dashboard uses only
  2020.
- Raw values in #365: shares are 0–1; per capita income is dollars; PM2.5 µg/m³; ozone ppm; diesel
  PM tons/year; drinking water a CalEnviroScreen 4.0 index; retail density jobs per acre; life
  expectancy years; domain and HPI "scores" are z-score sums with no unit.

## 1. Catalog dataset `hpi`

```python
'hpi': lambda: _dataset(
    'hpi', 'Healthy Places Index',
    'Community conditions linked to life expectancy, ranked for every California census tract.',
    'Public Health Alliance of Southern California, California Healthy Places Index 3.0',
    'Noncommercial use only, with attribution to the Public Health Alliance of Southern California',
    ['tract'],
    [_other(f.id, f.label, f.units, [], None) for f in HPI_FIELDS],
    meta_url=lambda: reverse('api:v2:hpi:hpi3-meta'),
),
```

`'hpi'` joins `DATASET_IDS` after `'calenviroscreen'`. `resolutions` is `[]` (no time) and `aggregate`
`None`. Display precision per field comes from `HPI_FIELDS` (below) through `display=`.
`HPI_FIELDS` lives in a new `camp/apps/hpi/fields.py`: one record per entry type with `id`, `label`,
`units`, `model_field` (the `HPI3` column, `None` for none), `group`, `role`, `format`, `precision`,
`healthier`, `source`, `summary`, `description`, `link`. The catalog, meta and values endpoints all
read it, so they can't disagree.

### The entry types (permanent ids; for the user's review)

`format`: `percent` = stored 0–1, shown ×100 with "%"; `number`; `currency` (US dollars).
`healthier`: which raw value is healthier (`higher`, `lower`, or `—` for context). Every field with
a percentile is "higher percentile = healthier", whatever the raw direction.

**Overall**

| id | label | model field | units / format | source |
|---|---|---|---|---|
| `hpi-score` | Healthy Places Index score | `hpi` | score / number (2 dp) | HPI 3.0, 2022 |
| `hpi-life-expectancy` | Life expectancy at birth | `leb` | years / number (1 dp) | CDC USALEEP, 2010–2015 |

**Policy action areas** (score / number, 2 dp; link = PHASoCal's policy guide page)

| id | label | model field | weight | link |
|---|---|---|---|---|
| `hpi-economic` | Economic | `economic` | 35% | `https://policies.healthyplacesindex.org/economic` |
| `hpi-education` | Education | `education` | 18% | `…/education` |
| `hpi-social` | Social | `social` | 13% | `…/social` |
| `hpi-transportation` | Transportation | `transportation` | 13% | `…/transportation` |
| `hpi-housing` | Housing | `housing` | 5.3% | `…/housing` |
| `hpi-healthcare-access` | Healthcare access | `insurance` | 5.3% | `…/healthcare-access` |
| `hpi-clean-environment` | Clean environment | `clean_enviro` | 5.2% | `…/clean-environment` |
| `hpi-neighborhood` | Neighborhood | `neighborhood` | 5.2% | `…/neighborhood` |

**Indicators**

| id | label | area | model field | units / format | healthier | source |
|---|---|---|---|---|---|---|
| `hpi-above-poverty` | Above poverty | economic | `abovepoverty` | % / percent | higher | ACS 2015–2019 |
| `hpi-employed` | Employed | economic | `employed` | % / percent | higher | ACS 2015–2019 |
| `hpi-per-capita-income` | Income per person | economic | `percapitaincome` | USD / currency | higher | ACS 2015–2019 |
| `hpi-bachelors-education` | Bachelor's degree or higher | education | `bachelorsed` | % / percent | higher | ACS 2015–2019 |
| `hpi-high-school-enrollment` | High school enrollment | education | `inhighschool` | % / percent | higher | ACS 2015–2019 |
| `hpi-preschool-enrollment` | Preschool enrollment | education | `inpreschool` | % / percent | higher | ACS 2015–2019 |
| `hpi-voting` | Voting | social | `voting` | % / percent | higher | UC Berkeley, 2020 |
| `hpi-census-response` | Census response | social | `censusresponse` | % / percent | higher | Census, 2020 |
| `hpi-automobile-access` | Car access | transportation | `automobile` | % / percent | higher | ACS 2015–2019 |
| `hpi-active-commuting` | Walking, biking or transit to work | transportation | `commute` | % / percent | higher | ACS 2015–2019 |
| `hpi-insured-adults` | Adults with health insurance | healthcare-access | `insured` | % / percent | higher | ACS 2015–2019 |
| `hpi-park-access` | Park access | neighborhood | `parkaccess` | % / percent | higher | GreenInfo, 2012 |
| `hpi-tree-canopy` | Tree canopy | neighborhood | `treecanopy` | % / percent | higher | NLCD, 2011 |
| `hpi-retail-density` | Shops and services nearby | neighborhood | `retail` | jobs per acre / number (1 dp) | higher | LODES, 2014–2018 |
| `hpi-homeownership` | Homeownership | housing | `homeownership` | % / percent | higher | ACS 2015–2019 |
| `hpi-housing-habitability` | Complete kitchens and plumbing | housing | `houserepair` | % / percent | higher | CHAS 2014–2018 |
| `hpi-uncrowded-housing` | Uncrowded housing | housing | `uncrowded` | % / percent | higher | ACS 2015–2019 |
| `hpi-homeowner-cost-burden` | Low-income homeowners with severe housing costs | housing | `ownsevere` | % / percent | lower | CHAS 2014–2018 |
| `hpi-renter-cost-burden` | Low-income renters with severe housing costs | housing | `rentsevere` | % / percent | lower | CHAS 2013–2017 |
| `hpi-pm25` | Fine particles (PM2.5) | clean-environment | `pm25` | µg/m³ / number (1 dp) | lower | CalEPA, 2015–2017 |
| `hpi-ozone` | Ozone | clean-environment | `ozone` | ppm / number (3 dp) | lower | CalEPA, 2017–2019 |
| `hpi-diesel-pm` | Diesel particulate matter | clean-environment | `dieselpm` | tons/year / number (2 dp) | lower | CalEPA, 2016 |
| `hpi-drinking-water` | Drinking water contaminants | clean-environment | `water_contam` | index / number (0 dp) | lower | CalEPA (CalEnviroScreen 4.0), 2011–2019 |

**Context** (no percentile; `healthier` none; "as published with HPI")

| id | label | model field | units / format |
|---|---|---|---|
| `hpi-population` | Population | `population` | people / number (0 dp) |
| `hpi-group-quarters` | Living in group quarters | `pct_group_quarters` | % / percent |
| `hpi-hispanic-latino` | Hispanic or Latino | `pop_latino_pct` | % / percent |
| `hpi-white` | White | `pop_white_pct` | % / percent |
| `hpi-black` | Black | `pop_black_pct` | % / percent |
| `hpi-asian` | Asian | `pop_asian_pct` | % / percent |
| `hpi-multiracial` | Two or more races | `pop_multiple_pct` | % / percent |
| `hpi-american-indian` | American Indian and Alaska Native | `pop_native_pct` | % / percent |
| `hpi-pacific-islander` | Pacific Islander | `pop_pacisl_pct` | % / percent |
| `hpi-other-race` | Another race | `pop_other_pct` | % / percent |

Ids are version-neutral (`hpi-score` is the score of the HPI version the server holds; meta names the
version). Quartile and the least-healthy flag aren't entry types: they belong to `hpi-score` (below).

### The field texts (for the user's review)

`summary` is one line for pickers and tooltips; `description` a few sentences for the "?" toggletip
and the profile. Plain words for families; exact for researchers.

- **`hpi-score`.** Summary: "How healthy a neighborhood's conditions are, compared with every
  California census tract." Description: "The California Healthy Places Index combines 23 community
  conditions, such as income, education, housing and clean air, that are linked to how long people
  live. Each census tract is ranked against about 7,800 California tracts: a rank of 30% means
  healthier conditions than 30% of them. Most of the data is from 2015 to 2019."
- **`hpi-life-expectancy`.** Summary: "How many years a baby born here can expect to live, on
  average." Description: "Estimated by the CDC's small-area life expectancy project from deaths in
  2010 to 2015. HPI chose and weighted its conditions by how closely they track life expectancy; it
  isn't part of the HPI score."
- **`hpi-economic`.** Summary: "Jobs, income and poverty." Description: "Whether people can afford
  the basics of a healthy life: employment, income per person, and the share of people living above
  twice the poverty line. The largest part of the HPI score (35%)."
- **`hpi-education`.** Summary: "School enrollment and college degrees." Description: "Preschool and
  high school enrollment, and adults with a bachelor's degree or higher. 18% of the HPI score."
- **`hpi-social`.** Summary: "Voting and census response." Description: "How engaged and represented
  a community is: turnout in the 2020 general election and response to the 2020 census. 13% of the
  HPI score."
- **`hpi-transportation`.** Summary: "Car access, and walking, biking or transit to work."
  Description: "Households with a car, and workers who walk, bike or take transit to work. 13% of
  the HPI score."
- **`hpi-housing`.** Summary: "Homeownership, housing quality, crowding and housing costs."
  Description: "Homeownership, homes with complete kitchens and plumbing, uncrowded homes, and
  low-income households that don't spend more than half their income on housing. 5.3% of the HPI
  score."
- **`hpi-healthcare-access`.** Summary: "Adults with health insurance." Description: "The share of
  adults aged 18 to 64 with health insurance. 5.3% of the HPI score."
- **`hpi-clean-environment`.** Summary: "Air pollution and drinking water." Description: "Fine
  particles (PM2.5), ozone, diesel particulate matter and drinking water contaminants, from
  California's CalEnviroScreen. These are estimates for 2011 to 2019, not SJVAir measurements. 5.2%
  of the HPI score."
- **`hpi-neighborhood`.** Summary: "Parks, trees, and shops and services nearby." Description: "Park
  access, tree canopy, and the density of shops, food stores, entertainment and schools. 5.2% of the
  HPI score."
- **`hpi-above-poverty`.** "The share of people whose income is more than twice the federal poverty
  level."
- **`hpi-employed`.** "The share of people aged 25 to 64 who have a job."
- **`hpi-per-capita-income`.** "Average income per person, in dollars a year."
- **`hpi-bachelors-education`.** "The share of adults over 25 with a bachelor's degree or higher."
- **`hpi-high-school-enrollment`.** "The share of 15- to 17-year-olds enrolled in school."
- **`hpi-preschool-enrollment`.** "The share of 3- and 4-year-olds enrolled in preschool."
- **`hpi-voting`.** "The share of registered voters who voted in the 2020 general election."
- **`hpi-census-response`.** "The share of households that answered the 2020 census."
- **`hpi-automobile-access`.** "The share of households with a car."
- **`hpi-active-commuting`.** "The share of workers who walk, bike or take transit to work (people
  working from home aren't counted)."
- **`hpi-insured-adults`.** "The share of adults aged 18 to 64 with health insurance."
- **`hpi-park-access`.** "The share of people living within half a mile of a park, beach or open
  space larger than an acre."
- **`hpi-tree-canopy`.** "How much of the area is shaded by trees, weighted toward where people
  live."
- **`hpi-retail-density`.** "Jobs per acre in shops, food stores, entertainment and schools: a sign
  of how many everyday places are nearby."
- **`hpi-homeownership`.** "The share of occupied homes lived in by their owners."
- **`hpi-housing-habitability`.** "The share of homes with a complete kitchen and plumbing."
- **`hpi-uncrowded-housing`.** "The share of homes with no more than one person per room."
- **`hpi-homeowner-cost-burden`.** "The share of low-income homeowners who spend more than half their
  income on housing. Lower is healthier."
- **`hpi-renter-cost-burden`.** "The share of low-income renters who spend more than half their
  income on housing. Lower is healthier."
- **`hpi-pm25`.** "The yearly average of fine particle pollution (PM2.5), 2015 to 2017, estimated by
  California's CalEnviroScreen. Not an SJVAir measurement. Lower is healthier."
- **`hpi-ozone`.** "Summer ozone: the average of each day's highest 8-hour ozone, May to October,
  2017 to 2019, estimated by CalEnviroScreen. Not an SJVAir measurement. Lower is healthier."
- **`hpi-diesel-pm`.** "Diesel particulate emissions from on-road and off-road engines in and around
  the tract, in 2016. Lower is healthier."
- **`hpi-drinking-water`.** "CalEnviroScreen's drinking water contaminant index, from contaminants
  measured in local water systems, 2011 to 2019. Lower is healthier."
- **Context fields.** `hpi-population`: "The number of people living in the tract." 
  `hpi-group-quarters`: "The share of residents living in dorms, nursing homes, prisons and similar
  places. HPI leaves out tracts where this is half or more." Race and ethnicity:
  "The share of residents who are {label}, as published with HPI." (one sentence each, written out,
  not built from a template).

Indicator `summary` and `description` are the same text. Each indicator's `link` is its PHASoCal
page (`https://policies.healthyplacesindex.org/<area>/<indicator>`, from the policy site's
navigation, checked 2026-12-15); the build checks each link answers before the PR and leaves a dead
one out. Context fields have no link.

### Shared texts (meta `texts`)

- `percentile`: "Healthier conditions than {percent} of California census tracts" (`{percent}` is
  the formatted percent; the client fills it in).
- `quartile`: per quartile 1–4: "Least healthy 25% of California tracts", "Second quartile", "Third
  quartile", "Healthiest 25% of California tracts".
- `not_scored`: "HPI doesn't score this tract: it has fewer than 1,500 residents, or half or more
  live in group quarters such as dorms, nursing homes or prisons."
- `not_covered`: "No Healthy Places Index data for this tract."
- `no_value`: "HPI has no value for this here."
- `estimates`: "Healthy Places Index values are estimates, mostly for 2015 to 2019. They aren't SJVAir
  measurements."

## 2. `GET /api/2.0/hpi/3.0/meta/`

Cached like `calheatscore/meta/` (`Cache-Control: public, max-age=3600`). Labels and texts are lazy
translations, so a server-side cache (if any) keys on language.

```json
{"data": {
  "version": "3.0",
  "vintage": {"data_years": "2015–2019", "published": 2022, "tract_year": 2020},
  "attribution": {
    "credit": "California Healthy Places Index, Public Health Alliance of Southern California",
    "citation": "Bodenreider C, Damicis A, Delaney T, et al. California Healthy Places Index 3.0. Public Health Alliance of Southern California; 2022. Technical report. Accessed {date}. https://files.healthyplacesindex.org/CA_HPI_3_Technical_Report.pdf",
    "copyright": "<the 2020 workbook notice, verbatim from datafiles/hpi/README.md>",
    "license": "Noncommercial use only, with attribution to the Public Health Alliance of Southern California.",
    "url": "https://www.healthyplacesindex.org/",
    "logo": null
  },
  "groups": [
    {"key": "overall", "label": "Overall", "entry_types": ["hpi-score", "hpi-life-expectancy"]},
    {"key": "economic", "label": "Economic", "entry_type": "hpi-economic", "weight": 0.35,
     "entry_types": ["hpi-above-poverty", "hpi-employed", "hpi-per-capita-income"]},
    "… one per policy area, in weight order …",
    {"key": "context", "label": "About the people", "entry_types": ["hpi-population", "…"]}
  ],
  "fields": {"hpi-pm25": {"role": "indicator", "group": "clean-environment", "format": "number",
             "precision": 1, "percentile": true, "healthier": "lower", "source": "CalEPA, 2015–2017",
             "summary": "…", "description": "…", "link": "https://…"}},
  "texts": {"percentile": "…", "quartile": {"1": "…"}, "not_scored": "…", "not_covered": "…",
            "no_value": "…", "estimates": "…"},
  "scales": {"hpi-score": {"…Scale, id hpi-score…"}, "hpi-pm25": {"…"}, "…one per entry type…": {}}
}}
```

`fields` covers every entry type; `role` is `overall`, `policy-area`, `indicator` or `context`.
`scales` is keyed by entry-type id, as `hms/meta/` and `calheatscore/meta/` are (the server's rule:
scale ids are catalog entry-type ids), one scale per field: the one a Map shades it with. A field
with a percentile is shaded by its percentile; a context field by its value. `{date}` in the citation is filled by the client (the CSV's download date).

### Scales (`camp/apps/hpi/scales.py`, the shared Scale shape; level keys permanent)

Three templates; each field's scale is its template with `id` = the entry type and `label` = the
field's label (so `test_domain_scale_labels_match_catalog`'s rule holds).

- **Percentile** (every field with a percentile; units "" (dropped 2026-12-15, so the legend title is the field's label), kind `range`, source
  PHASoCal, `tier` `null` throughout: no severity). Five levels on the 0–1 percentile, half-open:
  `0-20` "Healthier than 0–20% of California tracts", `20-40`, `40-60`, `60-80`, `80-100`
  (top `max` null). Colours, light to dark as conditions get healthier, from ColorBrewer's
  colour-blind-safe sequential YlGnBu: `#ffffcc`, `#a1dab4`, `#41b6c4`, `#2c7fb8`, `#253494`. Not
  the AQI colours. Quintiles, not quartiles: half the Valley's tracts are in quartile 1, so
  quartiles would shade it nearly one colour.
- **Share** (the percent context fields; units "%", on 0–1 values): `0-20` … `80-100`, ColorBrewer
  Purples `#f2f0f7`, `#cbc9e2`, `#9e9ac8`, `#756bb1`, `#54278f`. Neutral: no healthier direction.
- **Population** (`hpi-population`; units "people"): `0-2500`, `2500-4000`, `4000-5500`,
  `5500-7000`, `7000+` (2020 Valley tracts: median 4,254, max 12,940), the same Purples.

## 3. `GET /api/2.0/hpi/3.0/values/?field=<entry type>`

Every 2020 `HPI3` row's value and percentile for one field, unpaginated, ordered by tract code.
`field` must be an `hpi-*` entry type (400 otherwise, with the error naming the parameter).
`Cache-Control: public, max-age=3600`.

```json
{"data": {
  "field": "hpi-score",
  "tracts": {
    "06019000100": {"value": null, "percentile": null, "scored": false},
    "06019000200": {"value": -1.33, "percentile": 0.007, "scored": true, "quartile": 1,
                    "least_healthy": true}
  }
}}
```

- Keys are 11-digit tract codes (`Region.external_id`).
- `scored` is `hpi is not None` (whether HPI scored the tract); the client words a blank with
  `not_scored` when false, `no_value` when true.
- Context fields send `"percentile": null` always.
- `quartile` and `least_healthy` appear only for `hpi-score`.
- Tracts with no `HPI3` row are absent (the client words them `not_covered`).
- Values are as stored (shares 0–1).

## 4. Tract names on #365's rows

`name`: the tract's `namelsad` ("Census Tract 1") + ", " + its county's name ("Fresno
County"), the county found by `countyfp` among county regions; `namelsad` alone if the
county isn't found. Both `namelsad` and `countyfp` are read from `Region.metadata`. If `namelsad`
is missing, the name is the regions tract template ("Census Tract {name}",
`Region.TYPE_NAME_TEMPLATES`) applied to the region's `name`. Added to the list, detail and values rows (`"name"` key in each tract object),
without an extra query per row (prefetch or one county map per request). The values endpoint's
cache covers it. The general `regions/meta/` `name_template` doesn't change (the user,
2026-12-15).

**The PR description says plainly** that this adds a `name` field to #365's list and detail
responses (dmpayton's endpoints), additive, inside this stacked PR.

## Tests

- Catalog: `hpi` is listed with every `HPI_FIELDS` id, `resolutions == []`, `meta_url` resolving;
  existing datasets' entries come back unchanged (pin).
- Meta: shape; every catalog id has a `fields` entry and vice versa; each group's entry types exist;
  scales validate against the shared Scale shape (levels contiguous, top `max` null).
- Values: a known tract's value and percentile; an unscored tract (`scored: false`, nulls); a 2010
  row excluded; a bad `field` is a 400; a context field's `percentile` is null; `quartile` and
  `least_healthy` only on `hpi-score`; query count independent of row count.
- Names: list, detail and values carry "Census Tract 1, Fresno County"; missing county falls back.
- The explorers: their endpoints come back unchanged (they share no code with this, so the pin is
  the existing explorer tests passing).
- OpenAPI test (#365 added `hpi` to it): updated for the two new endpoints.

## Spec 2 additions (2026-12-15)

The dashboard's Map needed two small things in the meta reply:

- `texts.no_score_label`: "No HPI score", a short legend label for tracts with no HPI score (the
  longer `not_scored` text stays for cards).
- A top-level `outline` scale (not inside `scales`): one level, `least-healthy`, "Least healthy 25% of
  California tracts", colour `#dd3497`, `value` 1, `opacity` 0. The Map draws it as an outline around
  the least healthy tracts. Nothing else changes.

## Deploy

#365 is merged into `main` (2026-12-15, merge 07fc5f6e) and this PR targets `main` directly. After
#365's own deploy step (`migrate`, then `import_hpi`), this needs nothing more: no migration,
backfill or cache bump. The user runs every production command.

## Deferred (recorded in data-dashboard's `DEFERRED.md`, "sjvair.com", in the same change)

- Nothing new beyond the HPI design's entries. If a policy link is dead at build time, its removal
  is recorded there.
