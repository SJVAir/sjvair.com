from decimal import Decimal

from django.contrib.gis.geos import Point
from django.core.cache import cache
from django.http import QueryDict
from django.test import SimpleTestCase, TestCase

from camp.apps.emissions import cepam, stats
from camp.apps.emissions.models import CountyInventory, EmissionsRecord, Facility, SourceImport, ToxicPollutant
from camp.apps.emissions.pollutants import CRITERIA, NH3, POLLUTANTS, PRECURSORS
from camp.apps.emissions.tests import publish_pm25
from camp.apps.regions.models import Region


def scope(**params):
    """A resolved Scope from query parameters, as a request would give them (strings)."""
    query = QueryDict(mutable=True)
    for key, value in params.items():
        query[key] = str(value)
    return stats.resolve_scope(query)


class StatsTestCase(TestCase):
    fixtures = ['regions.yaml', 'emissions.yaml']

    def setUp(self):
        cache.clear()
        publish_pm25()
        self.fresno = Region.objects.get(type=Region.Type.COUNTY, slug='fresno')
        self.kern = Region.objects.get(type=Region.Type.COUNTY, slug='kern')
        self.plant = Facility.objects.get(name='TEST PLANT')
        self.cement = Facility.objects.get(name='TEST CEMENT')
        self.gas = Facility.objects.get(name='TEST GAS STATION')


class PollutantTests(TestCase):
    def test_units(self):
        assert POLLUTANTS['nox'].unit == 'tons'
        assert POLLUTANTS['nox'].display(2) == 2
        assert POLLUTANTS['cancer'].unit == 'share' and POLLUTANTS['cancer'].unit_label == 'share of Valley total'
        assert POLLUTANTS['chronic'].weighted and not POLLUTANTS['nox'].weighted
        assert POLLUTANTS['pm'].label == 'Total PM'

    def test_acute(self):
        assert POLLUTANTS['acute'].weight_field == 'acute_weight'
        assert POLLUTANTS['acute'].unit == 'share' and POLLUTANTS['acute'].toxic
        assert stats.resolve_toxic('acute').key == 'acute'

    def test_pm25(self):
        pm25 = POLLUTANTS['pm25']
        assert (pm25.label, pm25.unit) == ('PM2.5', 'tons')
        assert CRITERIA[0] is pm25


class ScopeTests(StatsTestCase):
    def test_defaults(self):
        s = scope()
        assert s.year == 2024
        assert s.county is None
        assert s.pollutant.key == 'pm25'
        assert not s.minor and not s.toxics

    def test_bad_values_fall_back(self):
        s = scope(year=1999, county='nowhere', pollutant='bogus')
        assert (s.year, s.county, s.pollutant.key) == (2024, None, 'pm25')

    def test_toxics_and_county(self):
        s = scope(toxics=1, county='fresno', minor=1)
        assert s.toxics and s.minor
        assert s.pollutant.key == 'cancer'
        assert s.county == self.fresno

    def test_query_drops_defaults(self):
        assert scope().query() == ''
        assert scope(year=2023, county='fresno').query() == '?year=2023&county=fresno'
        assert scope().query(pollutant='rog') == '?pollutant=rog'
        assert scope(toxics=1).query() == '?toxics=1'


class ToxicResolutionTests(StatsTestCase):
    def test_weighted_keys_slugs_and_legacy_keys(self):
        assert stats.resolve_toxic('cancer').weight_field == 'cancer_weight'
        assert stats.resolve_toxic('chronic').unit == 'share'
        benzene = stats.resolve_toxic('benzene')
        assert benzene.key == 'benzene' and benzene.pollutant_id == 1 and benzene.unit == 'lbs'
        ToxicPollutant.objects.filter(pk=1).update(slug='benzene-x')
        assert stats.resolve_toxic('benzene').key == 'benzene-x'          # a legacy key resolves by CARB id
        assert stats.legacy_toxic_slug({'toxics': '1', 'pollutant': 'benzene'}) == 'benzene-x'
        assert stats.legacy_toxic_slug({'pollutant': 'benzene'}) is None
        assert stats.legacy_toxic_slug({'toxics': '1', 'pollutant': 'cancer'}) is None

    def test_unknown_and_precursor_fall_back_to_cancer(self):
        assert stats.resolve_toxic('bogus').key == 'cancer'
        assert stats.resolve_toxic('ammonia').key == 'cancer'
        assert scope(toxics=1).pollutant.key == 'cancer'
        assert scope(toxics=1, pollutant='diesel-pm').pollutant.key == 'diesel-pm'

    def test_toxic_options_order_and_precursor_exclusion(self):
        keys = [p.key for p in stats.toxic_options(2024)]
        assert keys == ['cancer', 'chronic', 'acute', 'diesel-pm', 'benzene', 'isopropyl-alcohol']
        assert [p.key for p in stats.toxic_options(2023)] == ['cancer', 'chronic', 'acute', 'benzene']

    def test_query_drops_the_toxics_default(self):
        assert scope(toxics=1).query() == '?toxics=1'
        assert scope(toxics=1, pollutant='benzene').query() == '?pollutant=benzene&toxics=1'


class TotalsAndRanksTests(StatsTestCase):
    def test_totals_exclude_minor_sources_by_default(self):
        totals = stats.totals(scope())
        assert totals['facilities'] == 2
        assert totals['nox'] == 106.0
        assert totals['rog'] is None
        assert stats.totals(scope(minor=1))['facilities'] == 3
        assert stats.totals(scope(minor=1))['rog'] == 0.2

    def test_county_scope(self):
        assert stats.totals(scope(county='kern'))['nox'] == 100.0

    def test_pm25_totals(self):
        assert round(float(stats.totals(scope(year=2024, pollutant='pm25'))['pm25']), 6) == 15.9

    def test_ranks(self):
        assert stats.ranks(scope()) == {self.cement.pk: 1, self.plant.pk: 2}

    def test_ties_share_a_rank(self):
        EmissionsRecord.objects.filter(facility=self.plant, year=2024).update(nox=100)
        assert stats.ranks(scope(pollutant='nox')) == {self.cement.pk: 1, self.plant.pk: 1}

    def test_facility_table_filters_and_sorts(self):
        names = [r.facility.name for r in stats.facility_table(scope())]
        assert names == ['TEST CEMENT', 'TEST PLANT']
        assert [r.facility.name for r in stats.facility_table(scope(), sort='name')] == ['TEST CEMENT', 'TEST PLANT']
        assert [r.facility.name for r in stats.facility_table(scope(), q='plant')] == ['TEST PLANT']
        assert [r.facility.name for r in stats.facility_table(scope(), sector='cement-minerals')] == ['TEST CEMENT']

    def test_with_ranks(self):
        s = scope()
        rows = stats.with_ranks(stats.facility_table(s), stats.ranks(s))
        assert [(rank, record.facility.name) for rank, record in rows] == [(1, 'TEST CEMENT'), (2, 'TEST PLANT')]

    def test_one_toxic_in_pounds(self):
        s = scope(toxics=1, pollutant='benzene')
        assert stats.totals(s)['value'] == 2.0
        assert stats.totals(scope(toxics=1, pollutant='benzene', minor=1))['value'] == 2.5
        assert stats.ranks(s) == {self.plant.pk: 1}
        # The cement plant has no benzene row: its value is None, not missing.
        assert dict(stats.values(s)) == {self.plant.pk: 2.0, self.cement.pk: None}

    def test_weighted_values_are_shares_that_sum_to_one(self):
        # 2024 cancer weights: plant 0.4466, cement 23.1, gas station 0.11165 (fixture comments).
        total = 23.65825
        everyone = scope(toxics=1, minor=1)
        shares = dict(stats.values(everyone))
        assert abs(shares[self.cement.pk] - 23.1 / total) < 1e-9
        assert abs(shares[self.plant.pk] - 0.4466 / total) < 1e-9
        assert abs(sum(shares.values()) - 1.0) < 1e-9
        assert abs(stats.totals(everyone)['value'] - 1.0) < 1e-9
        # Minor sources off: the shares are of the same Valley total, so they no longer sum to one.
        assert abs(stats.totals(scope(toxics=1))['value'] - (23.1 + 0.4466) / total) < 1e-9
        assert stats.ranks(scope(toxics=1)) == {self.cement.pk: 1, self.plant.pk: 2}
        totals = stats.valley_totals('cancer_weight')
        assert set(totals) == {2023, 2024}
        assert abs(totals[2023] - 0.2233) < 1e-9 and abs(totals[2024] - total) < 1e-9

    def test_chronic_measure(self):
        shares = dict(stats.values(scope(toxics=1, pollutant='chronic', minor=1)))
        total = 2.0 * 0.005706666666666667 + 10 * 0.003424 + 0.5 * 0.005706666666666667
        assert abs(shares[self.cement.pk] - 0.03424 / total) < 1e-9

    def test_acute_measure(self):
        shares = dict(stats.values(scope(toxics=1, pollutant='acute', minor=1)))
        assert shares[self.plant.pk] > 0
        assert abs(sum(v for v in shares.values() if v) - 1.0) < 1e-9

    def test_precursor_is_not_a_toxic(self):
        # Ammonia has weights 0 and kind precursor: 100 lbs of it move nothing.
        ToxicPollutant.objects.filter(carb_id='7664417').update(cancer_weight=5.0)
        cache.clear()
        assert abs(stats.valley_totals('cancer_weight')[2024] - 23.65825) < 1e-9

    def test_facility_table_sorts_on_the_measure(self):
        names = [r.facility.name for r in stats.facility_table(scope(toxics=1))]
        assert names == ['TEST CEMENT', 'TEST PLANT']
        assert [r.facility.name for r in stats.facility_table(scope(toxics=1), sort='value')] == ['TEST PLANT', 'TEST CEMENT']
        assert abs(stats.facility_table(scope(toxics=1))[0].value - 23.1 / 23.65825) < 1e-9

    def test_share_baseline_floor(self):
        assert stats.comparable_baseline(0.0002, 'share') and not stats.comparable_baseline(0.00005, 'share')


class BreakdownTests(StatsTestCase):
    def test_sector_breakdown(self):
        rows = stats.sector_breakdown(scope(pollutant='nox'))
        assert rows[0]['sector'] == Facility.Sector.CEMENT_MINERALS
        assert rows[0]['value'] == 100.0
        assert round(rows[0]['share'], 3) == round(100 / 106, 3)
        assert rows[0]['facilities'] == 1

    def test_county_breakdown_ignores_the_county_scope(self):
        rows = stats.county_breakdown(scope(county='fresno'))
        assert {row['county'] for row in rows} == {self.fresno, self.kern}

    def test_county_breakdown_for_a_sector(self):
        rows = stats.county_breakdown(scope(pollutant='nox'), sector='glass')
        assert [(row['county'], row['value']) for row in rows] == [(self.fresno, 6.0)]

    def test_by_year(self):
        assert stats.by_year(scope(pollutant='nox')) == [{'year': 2023, 'value': 3.0}, {'year': 2024, 'value': 106.0}]
        assert stats.by_year(scope(pollutant='nox'), facility=self.plant) == [{'year': 2023, 'value': 3.0}, {'year': 2024, 'value': 6.0}]
        assert stats.by_year(scope(pollutant='nox'), sector='cement-minerals') == [{'year': 2024, 'value': 100.0}]

    def test_sector_trends(self):
        trends = stats.sector_trends(scope(pollutant='nox'))
        assert trends['glass'] == [{'year': 2023, 'value': 3.0}, {'year': 2024, 'value': 6.0}]

    def test_by_year_and_breakdowns_for_a_weighted_measure(self):
        s = scope(toxics=1, minor=1)
        assert [(row['year'], round(row['value'], 6)) for row in stats.by_year(s)] == [(2023, 1.0), (2024, 1.0)]
        assert round(stats.by_year(scope(toxics=1), facility=self.plant)[1]['value'], 6) == round(0.4466 / 23.65825, 6)
        sectors = {row['sector']: row for row in stats.sector_breakdown(s)}
        assert round(sectors['cement-minerals']['value'], 6) == round(23.1 / 23.65825, 6)
        assert round(sectors['cement-minerals']['share'], 6) == round(23.1 / 23.65825, 6)
        counties = {row['county']: row['value'] for row in stats.county_breakdown(s)}
        assert round(counties[self.kern], 6) == round((23.1 + 0.11165) / 23.65825, 6)

    def test_toxics_breakdown(self):
        breakdown = stats.toxics_breakdown(scope(toxics=1))
        assert [part['name'] for part in breakdown['parts']] == ['Diesel PM', 'Benzene']
        assert round(breakdown['parts'][0]['share'], 6) == round(23.1 / (23.1 + 0.4466), 6)
        assert breakdown['parts'][1]['slug'] == 'benzene'
        assert round(breakdown['valley_share'], 6) == round((23.1 + 0.4466) / 23.65825, 6)
        assert stats.toxics_breakdown(scope(toxics=1, county='fresno', year=2023))['parts'][0]['name'] == 'Benzene'
        assert stats.toxics_breakdown(scope(toxics=1, county='fresno', year=2023, pollutant='benzene')) is not None  # any toxics scope, not only the weighted ones
        top = stats.toxics_breakdown(scope(toxics=1, minor=1), top=1)
        assert [part['name'] for part in top['parts']] == ['Diesel PM', 'Other']


class CountyContextTests(StatsTestCase):
    def inventory(self, county, source_type, nox):
        CountyInventory.objects.create(
            county=county, year=2024, inventory=cepam.INVENTORY, source_type=source_type,
            eic=f'{county.pk}-{source_type}', nox=nox,
        )

    def test_context_in_tons_per_year(self):
        self.inventory(self.fresno, 'stationary', 0.1)
        self.inventory(self.fresno, 'mobile', 0.9)
        self.inventory(self.kern, 'stationary', 1.0)
        context = stats.county_context(scope(pollutant='nox'))
        assert round(context['total'], 6) == 2.0 * 365
        parts = {part['source_type']: part for part in context['parts']}
        assert round(parts['stationary']['tons'], 6) == round(1.1 * 365, 6)
        assert round(parts['mobile']['share'], 6) == round(0.9 / 2.0, 6)
        assert parts['areawide']['tons'] == 0
        assert context['facilities'] == 106.0
        assert context['base_year'] == cepam.BASE_YEAR

    def test_county_scope_uses_that_county_only(self):
        self.inventory(self.fresno, 'stationary', 0.1)
        self.inventory(self.kern, 'stationary', 1.0)
        assert round(stats.county_context(scope(pollutant='nox', county='kern'))['total'], 6) == 365.0

    def test_none_for_toxics_or_missing_years(self):
        self.inventory(self.fresno, 'stationary', 0.1)
        assert stats.county_context(scope(toxics=1)) is None
        assert stats.county_context(scope(year=2023)) is None


class TrendChartDataTests(StatsTestCase):
    """The Overview's sectors stack and all-sources share by year."""

    def test_context_trend_is_the_facilities_share_by_year(self):
        for year, nox in ((2023, 1.0), (2024, 2.0)):
            CountyInventory.objects.create(county=self.fresno, year=year, inventory=cepam.INVENTORY, source_type='mobile', eic='723', nox=nox)
        rows = stats.county_context_trend(scope(pollutant='nox', county='fresno'))
        assert [row['year'] for row in rows] == [2023, 2024]
        for row in rows:
            assert round(row['share'], 6) == round(row['facilities'] / row['total'], 6)
        assert round(rows[1]['total'], 6) == 2.0 * 365
        # Valley-wide (no county), toxics and ammonia: no line.
        assert stats.county_context_trend(scope(pollutant='nox')) == []
        assert stats.county_context_trend(scope(county='fresno', toxics=1)) == []

    def test_sector_stack_keeps_the_largest_then_the_rest(self):
        # NOx, which the fixture has for two years (PM2.5 has one, and a stack needs two).
        stack = stats.sector_stack(scope(pollutant='nox'))
        assert stack['years'] == sorted(stack['years']) and len(stack['years']) >= 2
        labels = [row['label'] for row in stack['series']]
        assert len(stack['series']) <= stats.STACK_SECTORS + 1
        # Every year's parts add up to that year's total.
        totals = {row['year']: row['value'] for row in stats.by_year(scope(pollutant='nox'))}
        for i, year in enumerate(stack['years']):
            assert round(sum(row['values'][i] for row in stack['series']), 6) == round(totals[year], 6)
        assert labels[0]  # largest first, by name


class FacilityDetailStatsTests(StatsTestCase):
    def test_facility_ranks(self):
        rows = {row['pollutant'].key: row for row in stats.facility_ranks(self.cement, 2024)}
        assert rows['nox']['value'] == 100.0
        assert (rows['nox']['county_rank'], rows['nox']['county_count']) == (1, 1)
        assert (rows['nox']['sector_rank'], rows['nox']['sector_count']) == (1, 1)
        assert rows['nox']['county_share'] == 1.0
        assert rows['rog']['value'] is None

    def test_null_pm25_is_unreported(self):
        # TEST GAS STATION's 2024 record has pm25 null: it is unreported, not ranked as 0
        rows = {row['pollutant'].key: row for row in stats.facility_ranks(self.gas, 2024)}
        assert rows['pm25']['value'] is None
        assert (rows['pm25']['county_rank'], rows['pm25']['sector_rank'], rows['pm25']['county_share']) == (None, None, None)

    def test_facility_toxics_rows(self):
        rows = stats.facility_toxics(self.plant, 2024)
        assert [row['pollutant'].slug for row in rows] == ['benzene', 'isopropyl-alcohol']   # no ammonia; weighted first
        benzene, isopropyl = rows
        assert (benzene['value'], benzene['previous'], benzene['previous_year']) == (2.0, 1.0, 2023)
        assert round(benzene['share'], 6) == round(0.4466 / 23.65825, 6)
        assert benzene['has_cancer_value'] and benzene['hazard']
        assert isopropyl['share'] is None and not isopropyl['has_cancer_value'] and not isopropyl['hazard']
        assert isopropyl['previous'] is None and isopropyl['previous_year'] == 2023
        assert stats.facility_toxics(self.cement, 2023) == []

    def test_hot_spots(self):
        record = self.plant.emissions.get(year=2024)
        assert stats.hot_spots(record) is None
        EmissionsRecord.objects.filter(pk=record.pk).update(total_score=12.5, hra=4.27)
        record.refresh_from_db()
        assert stats.hot_spots(record) == {'total_score': 12.5, 'hra': 4.27, 'chindex': None, 'ahindex': None}
        assert stats.hot_spots(None) is None

    def test_large_changes(self):
        # nox 3 -> 6 is +100%; pm 0.8 -> 1.0 (+25%) and pm10 0.5 -> 0.6 (+20%) are under the 50% threshold.
        changes = stats.large_changes(self.plant, 2024)
        assert [(c['pollutant'].key, c['year'], c['previous_year'], round(c['pct'])) for c in changes] == [('nox', 2024, 2023, 100)]

    def test_large_changes_ignores_a_base_under_min_base(self):
        EmissionsRecord.objects.filter(facility=self.plant, year=2023).update(sox=0.05)
        EmissionsRecord.objects.filter(facility=self.plant, year=2024).update(sox=1.0)
        changes = stats.large_changes(self.plant, 2024)
        assert 'sox' not in [c['pollutant'].key for c in changes]

    def test_large_changes_only_covers_the_shown_year(self):
        # The nox 3 -> 6 (+100%) change is between 2023 and 2024; asking about
        # 2023 (no 2022 record to compare against) must not surface it.
        assert stats.large_changes(self.plant, 2023) == []


class PrecursorTests(StatsTestCase):
    def test_nh3_is_a_criteria_side_pollutant_in_tons(self):
        assert NH3.key == 'nh3' and NH3.precursor and not NH3.toxic and not NH3.weighted
        assert NH3.unit == 'tons' and NH3.unit_label == 'tons/yr'
        assert POLLUTANTS['nh3'] is NH3 and PRECURSORS == [NH3]
        s = scope(pollutant='nh3')
        assert s.pollutant is NH3 and not s.toxics
        assert s.query() == '?pollutant=nh3'
        assert scope(toxics=1, pollutant='nh3').pollutant.key == 'cancer'  # never a toxic

    def test_values_are_lbs_over_2000(self):
        # The fixture: TEST PLANT reported 100 lbs of ammonia in 2024; nobody else reported any.
        s = scope(pollutant='nh3')
        assert dict(stats.values(s)) == {self.plant.pk: 0.05, self.cement.pk: None}
        assert stats.totals(s)['value'] == 0.05
        assert stats.ranks(s) == {self.plant.pk: 1}
        assert [r.facility.name for r in stats.facility_table(s)] == ['TEST PLANT', 'TEST CEMENT']
        # 2023 has no ammonia row at all: no data, not 0.
        assert stats.by_year(s, facility=self.plant) == [{'year': 2024, 'value': 0.05}]
        sectors = {row['sector']: row['value'] for row in stats.sector_breakdown(s)}
        assert sectors['glass'] == 0.05 and sectors['cement-minerals'] == 0.0

    def test_county_context_is_none_for_ammonia(self):
        CountyInventory.objects.create(county=self.fresno, year=2024, inventory=cepam.INVENTORY, source_type='mobile', eic='723', nox=1.0)
        assert stats.county_context(scope(pollutant='nox', county='fresno')) is not None
        assert stats.county_context(scope(pollutant='nh3', county='fresno')) is None

    def test_facility_ranks_append_an_ammonia_row(self):
        rows = stats.facility_ranks(self.plant, 2024)
        assert [row['pollutant'].key for row in rows] == ['pm25', 'nox', 'rog', 'pm', 'pm10', 'sox', 'co', 'tog', 'nh3']
        nh3 = rows[-1]
        assert nh3['value'] == 0.05 and (nh3['county_rank'], nh3['county_count']) == (1, 1)
        assert (nh3['sector_rank'], nh3['sector_count']) == (1, 1) and nh3['county_share'] == 1.0
        assert [row['pollutant'].key for row in stats.facility_ranks(self.cement, 2024)][-1] == 'tog'
        assert stats.precursor_row(self.cement, 2024) is None


class SectorBoundsTests(StatsTestCase):
    def test_a_single_facility_sector_falls_back_to_none(self):
        # TEST PLANT is glass's only fixture facility: one point can't make a box.
        assert stats.sector_bounds(scope(), Facility.Sector.GLASS) is None

    def test_a_sector_with_spread_out_facilities_gets_its_own_box(self):
        extra = Facility.objects.create(
            county_code=10, air_district=self.plant.air_district, facid=999, name='EXTRA GLASS',
            county=self.plant.county, sic_code=self.plant.sic_code, sector=Facility.Sector.GLASS,
            point=Point(-121.0, 37.5),
        )
        EmissionsRecord.objects.create(facility=extra, year=2024, nox=1.0)
        bounds = stats.sector_bounds(scope(), Facility.Sector.GLASS)
        assert bounds is not None
        west, south, east, north = (float(v) for v in bounds.split(','))
        # The box's west/east are the extent of both facilities' longitudes
        # (TEST PLANT at -119.787, EXTRA GLASS at -121.0) -- its own edges,
        # not strictly between them.
        assert west <= -121.0 and east >= -119.787
        assert south < north


class DisplayCityTests(SimpleTestCase):
    def test_a_real_city_passes_through_title_cased(self):
        assert stats.display_city('BAKERSFIELD') == 'Bakersfield'
        assert stats.display_city('Fresno') == 'Fresno'

    def test_county_labels_are_suppressed(self):
        assert stats.display_city('KERN COUNTY') == ''
        assert stats.display_city('Fresno County') == ''

    def test_oilfield_labels_are_suppressed(self):
        assert stats.display_city('HEAVY OIL WESTERN') == ''
        assert stats.display_city('Light Oil Central') == ''

    def test_survey_descriptions_are_suppressed(self):
        assert stats.display_city('SEC6,T29S,R28E') == ''
        assert stats.display_city('Sec 6, T29S, R28E') == ''

    def test_various_locations_is_suppressed(self):
        assert stats.display_city('VARIOUS LOCATIONS') == ''

    def test_afb_keeps_its_casing(self):
        assert stats.display_city('EDWARDS AFB') == 'Edwards AFB'

    def test_blank_is_blank(self):
        assert stats.display_city('') == ''
        assert stats.display_city(None) == ''


class ExplicitPollutantTests(StatsTestCase):
    def test_a_named_default_stays_in_links(self):
        assert scope(pollutant='pm25').query() == '?pollutant=pm25'
        assert scope(pollutant='nox').query() == '?pollutant=nox'
        assert scope(pollutant='pm25', year=2023, county='fresno').query() == '?year=2023&county=fresno&pollutant=pm25'

    def test_an_unnamed_default_is_still_left_out(self):
        assert scope().query() == ''
        assert scope(pollutant='bogus').query() == ''
        # 2023 has no PM2.5, so its default is NOx: no pollutant in the link, just the year.
        assert scope(year=2023).query() == '?year=2023'

    def test_changing_only_the_year_keeps_what_the_user_picked(self):
        # A user on 2024 who picked NOx: the 2023 link must say so, or 2023's default (also NOx here) hides it
        # and, in a year with PM2.5, the default would swap it to PM2.5.
        picked = scope(pollutant='nox')
        assert picked.query(year=2023) == '?year=2023&pollutant=nox'
        picked_pm25 = scope(year=2023, pollutant='pm25')
        assert 'pollutant=pm25' in picked_pm25.query(year=2024)

    def test_a_named_toxic_is_kept(self):
        assert scope(toxics=1, pollutant='cancer').query() == '?pollutant=cancer&toxics=1'
        assert scope(toxics=1).query() == '?toxics=1'

    def test_resolve_scope_records_it(self):
        assert scope(pollutant='pm25').explicit and not scope().explicit and not scope(pollutant='bogus').explicit


class NoEstimateYearTests(StatsTestCase):
    """A year where every record is NULL (CARB has no PM2.5 for it) is no data, not zero."""

    def test_by_year_leaves_out_a_year_with_no_value(self):
        pm25 = [row['year'] for row in stats.by_year(scope(pollutant='pm25'))]
        assert 2024 in pm25 and 2023 not in pm25
        assert 2023 in [row['year'] for row in stats.by_year(scope(pollutant='nox'))]
        assert 2023 not in [row['year'] for row in stats.by_year(scope(pollutant='pm25'), facility=self.plant)]

    def test_sector_trends_leave_out_a_year_with_no_value(self):
        trends = stats.sector_trends(scope(pollutant='pm25'))
        assert trends and all(row['year'] != 2023 for points in trends.values() for row in points)

    def test_the_change_sentence_does_not_say_down_100_percent(self):
        from camp.apps.emissions.templatetags.emissions_explorer import year_change

        assert year_change(stats.by_year(scope(pollutant='pm25')), 2024) == ''
        assert year_change([{'year': 2023, 'value': None}, {'year': 2024, 'value': 3.0}], 2024) == ''
        assert year_change([{'year': 2023, 'value': 4.0}, {'year': 2024, 'value': 3.0}], 2024) == 'down 25% from 2023'


class PublishedThroughTests(TestCase):
    fixtures = ['regions.yaml', 'emissions.yaml']

    def setUp(self):
        cache.clear()
        # A new year whose crawl is under way: some PM2.5 already.
        EmissionsRecord.objects.create(facility=Facility.objects.get(name='TEST PLANT'), year=2025, pm25=Decimal('1.0'))

    def test_a_year_after_the_last_finished_crawl_stays_on_nox(self):
        publish_pm25('a24_cei_facems_geoid', last_year=2024)
        cache.clear()
        assert stats.default_criteria(2024) == 'pm25'
        assert stats.default_criteria(2025) == 'nox'

    def test_the_next_finished_crawl_covers_the_new_year(self):
        publish_pm25('a24_cei_facems_geoid', last_year=2024)
        publish_pm25('a25_cei_facems_geoid', last_year=2025)
        cache.clear()
        assert stats.default_criteria(2024) == 'pm25' and stats.default_criteria(2025) == 'pm25'

    def test_a_complete_import_without_last_year_covers_no_year(self):
        SourceImport.objects.create(source='pollution-map', version='a24', notes={'complete': True})
        cache.clear()
        assert stats.default_criteria(2024) == 'nox'
