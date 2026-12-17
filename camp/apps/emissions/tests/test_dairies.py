import pytest

from django.contrib.gis.geos import Point
from django.core.cache import cache
from django.test import TestCase

from camp.apps.emissions import areas, cepam, dairies
from camp.apps.emissions.importers import carbonmapper
from camp.apps.emissions.models import CountyInventory, Dairy, DairyHerd, Digester, SizeClass, herd_totals
from camp.apps.emissions.pollutants import POLLUTANTS, toxic_pollutant
from camp.apps.emissions.tests.test_areas import AROUND_PLANT, make
from camp.apps.regions.models import Region

# NEAR_BOTH, row: imported lazily inside MethaneTableTests (test_carbonmapper
# imports make_dairies from this module -- a module-level import here would
# be circular).

# Beside TEST PLANT (-119.787, 36.737), inside AROUND_PLANT; IN_KERN is by Bakersfield.
NEAR_PLANT = (-119.785, 36.735)
ALSO_NEAR_PLANT = (-119.78, 36.74)
IN_KERN = (-119.02, 35.37)


def set_city(dairy, city):
    """Update a dairy's normalized mailing city in address['city'] and save it."""
    dairy.address = dict(dairy.address, city=city)
    dairy.save(update_fields=['address'])
    return dairy


def make_dairy(cadd_id, name, lnglat, county, herds=None, digesters=(), city='Riverdale'):
    """A dairy with herds {year: {field: count}} (totals and size class computed) and digesters [(operational, shutdown)]."""
    dairy = Dairy.objects.create(
        cadd_id=cadd_id, place_id=cadd_id, name=name,
        address={'street': f'{cadd_id} Dairy Rd', 'city': city, 'zipcode': '93656'},
        point=Point(*lnglat, srid=4326), county=county, water_board='5F', cadd_version='2.0.0',
    )
    for year, counts in (herds or {}).items():
        DairyHerd.objects.create(
            dairy=dairy, year=year, milk_cows_ref_code='1', non_milking_ref_code='1',
            labeled_as_dairy=True, **counts, **herd_totals(counts),
        )
    for operational, shutdown in digesters:
        Digester.objects.create(dairy=dairy, operational_year=operational, shutdown_year=shutdown, source='DDRDP')
    return dairy


def make_dairies():
    """
    BIG DAIRY by TEST PLANT in Fresno: 2022 and 2023, a digester since 2019;
    2023 is 1,100 + 200 = 1,300 mature dairy cows and 300 other cattle, Large.
    SMALL DAIRY in Kern: 2023 only, 100 mature dairy cows and 50 other
    cattle, Small; a digester that ran 2015-2021 (shut down in 2021).
    CLOSED DAIRY by TEST PLANT: only empty herds.
    """
    fresno = Region.objects.get(type=Region.Type.COUNTY, slug='fresno')
    kern = Region.objects.get(type=Region.Type.COUNTY, slug='kern')
    big = make_dairy(
        1, 'BIG DAIRY', NEAR_PLANT, fresno,
        herds={2022: {'milk_cows': 1000, 'dry_cows': 200}, 2023: {'milk_cows': 1100, 'dry_cows': 200, 'old_heifers': 300}},
        digesters=[(2019, None)],
    )
    small = make_dairy(
        2, 'SMALL DAIRY', IN_KERN, kern,
        herds={2023: {'milk_cows': 100, 'young_calves': 50, 'beef_cattle': None}},
        digesters=[(2015, 2021)],
    )
    closed = make_dairy(3, 'CLOSED DAIRY', ALSO_NEAR_PLANT, fresno, herds={2021: {'milk_cows': 0}, 2023: {'milk_cows': 0}})
    return big, small, closed


def dairy_inventory(county, year=2023, rog=2.0):
    """CEPAM rows for `county`: dairy cattle (rog tons/day), plus silage and feedlot cattle, which don't count."""
    common = {'county': county, 'year': year, 'inventory': cepam.INVENTORY,
              'source_type': CountyInventory.SourceType.AREAWIDE, 'source_name': 'LIVESTOCK HUSBANDRY'}
    CountyInventory.objects.create(eic='620-618-0262-0101', material_name='AGRICULTURAL WASTE',
                                   subcategory_name='DAIRY CATTLE', rog=rog, pm=0.1, nox=0.0, **common)
    CountyInventory.objects.create(eic='620-618-0263-0000', material_name='SILAGE (UNSPECIFIED)',
                                   subcategory_name='SUB-CATEGORY UNSPECIFIED', rog=5.0, **common)
    CountyInventory.objects.create(eic='620-618-0262-0103', material_name='AGRICULTURAL WASTE',
                                   subcategory_name='FEEDLOT CATTLE', rog=1.0, **common)


class DairyTestCase(TestCase):
    fixtures = ['regions.yaml', 'emissions.yaml']

    def setUp(self):
        cache.clear()
        self.fresno = Region.objects.get(type=Region.Type.COUNTY, slug='fresno')
        self.kern = Region.objects.get(type=Region.Type.COUNTY, slug='kern')
        self.big, self.small, self.closed = make_dairies()

    def names(self, **kwargs):
        return [herd.dairy.name for herd in dairies.table(2023, **kwargs)]


class YearAndSummaryTests(DairyTestCase):
    def test_empty_herds_are_left_out(self):
        # CLOSED DAIRY's 2021 is its only 2021 herd, and it's empty.
        assert dairies.years() == [2022, 2023]
        assert dairies.latest_year() == 2023
        assert 'CLOSED DAIRY' not in self.names()
        assert dairies.summary(2023)['dairies'] == 2

    def test_summary(self):
        summary = dairies.summary(2023)
        assert summary == {
            'dairies': 2, 'mature_cows': 1400, 'milk_cows': 1200, 'milk_share': 1200 / 1750, 'cattle': 1750,
            'large': 1, 'digesters': 1, 'digester_share': 0.5,
        }
        kern = dairies.summary(2023, county=self.kern)
        assert (kern['dairies'], kern['large'], kern['digesters']) == (1, 0, 0)
        assert dairies.summary(2021) == {
            'dairies': 0, 'mature_cows': 0, 'milk_cows': 0, 'milk_share': None, 'cattle': 0,
            'large': 0, 'digesters': 0, 'digester_share': None,
        }
        assert dairies.summary(None)['dairies'] == 0

    def test_digester_operating_in_a_year(self):
        assert Digester.objects.operating_in(2018).count() == 1
        assert Digester.objects.operating_in(2020).count() == 2
        # SMALL's digester shut down in 2021, so it isn't operating in 2021.
        assert Digester.objects.operating_in(2021).count() == 1

    def test_other_cattle_leave_out_blank_counts(self):
        herd = DairyHerd.objects.get(dairy=self.small, year=2023)
        assert herd.beef_cattle is None and herd.other_cattle == 50
        assert herd.size_class == SizeClass.SMALL

    def test_a_herd_of_other_cattle_only_counts(self):
        # A heifer ranch: no mature dairy cows, but cattle, so it counts.
        make_dairy(4, 'HEIFER RANCH', IN_KERN, self.kern, herds={2023: {'milk_cows': 0, 'old_heifers': 400}})
        assert 'HEIFER RANCH' in self.names()
        summary = dairies.summary(2023)
        assert (summary['dairies'], summary['mature_cows'], summary['large']) == (3, 1400, 1)

    def test_trend(self):
        rows = dairies.trend()
        assert rows == [
            {'year': 2022, 'dairies': 1, 'mature_cows': 1200, 'other_cattle': 0},
            {'year': 2023, 'dairies': 2, 'mature_cows': 1400, 'other_cattle': 350},
        ]

    def test_size_classes_for_the_legends(self):
        sizes = dairies.size_classes()
        assert [(size['key'], size['label']) for size in sizes] == [('large', 'Large'), ('medium', 'Medium'), ('small', 'Small')]
        assert sizes[0]['threshold'] == '700 or more mature dairy cows, or 1,000 or more other cattle'
        assert sizes[1]['threshold'] == '200–699 mature dairy cows, or 300–999 other cattle'

    def test_a_reimport_clears_the_cache(self):
        assert dairies.summary(2023)['mature_cows'] == 1400
        DairyHerd.objects.filter(dairy=self.small, year=2023).update(mature_cows=900)
        assert dairies.summary(2023)['mature_cows'] == 1400
        dairies.clear_caches()
        assert dairies.summary(2023)['mature_cows'] == 2200


class TableTests(DairyTestCase):
    def test_sorts(self):
        assert self.names() == ['BIG DAIRY', 'SMALL DAIRY']
        assert self.names(sort='mature_cows') == ['SMALL DAIRY', 'BIG DAIRY']
        assert self.names(sort='-name') == ['SMALL DAIRY', 'BIG DAIRY']
        assert self.names(sort='county') == ['BIG DAIRY', 'SMALL DAIRY']
        assert self.names(sort='-county') == ['SMALL DAIRY', 'BIG DAIRY']
        assert self.names(sort='bogus') == ['BIG DAIRY', 'SMALL DAIRY']

    def test_city_sort_orders_by_the_normalized_city(self):
        # BIG and CLOSED default to Riverdale; give SMALL an earlier city name
        # so the normalized address['city'] drives the sort.
        set_city(self.small, 'Bakersfield')
        assert self.names(sort='city') == ['SMALL DAIRY', 'BIG DAIRY']
        assert self.names(sort='-city') == ['BIG DAIRY', 'SMALL DAIRY']

    def test_search_and_digester_columns(self):
        assert self.names(q='small') == ['SMALL DAIRY']
        rows = {herd.dairy.name: herd for herd in dairies.table(2023)}
        assert rows['BIG DAIRY'].digester is True and rows['BIG DAIRY'].digester_since == 2019
        assert rows['SMALL DAIRY'].digester is False and rows['SMALL DAIRY'].digester_since is None


class AreaTests(DairyTestCase):
    def test_zip_and_tract_by_point(self):
        Region.objects.filter(type=Region.Type.ZIPCODE).delete()
        zipcode = make(Region.Type.ZIPCODE, '93706', AROUND_PLANT)
        tract = make(Region.Type.TRACT, 'T1', AROUND_PLANT)
        assert dairies.region_index(Region.Type.TRACT)[self.big.pk] == tract.pk
        assert self.small.pk not in dairies.region_index(Region.Type.TRACT)
        # CLOSED DAIRY is in the tract too, but has no counted herd.
        assert dairies.summary(2023, area=areas.RegionArea(tract))['dairies'] == 1
        assert dairies.summary(2023, area=areas.RegionArea(zipcode))['dairies'] == 1

    def test_county_city_and_radius(self):
        assert self.names(area=areas.RegionArea(self.kern)) == ['SMALL DAIRY']
        city = make(Region.Type.CITY, 'Somewhere', AROUND_PLANT)
        assert self.names(area=areas.RegionArea(city)) == ['BIG DAIRY']
        assert self.names(area=areas.RadiusArea(36.737, -119.787, 1)) == ['BIG DAIRY']

    # No dairy's point falls inside this boundary; a match here only comes
    # from address['city'].
    FAR_AWAY = 'MULTIPOLYGON(((-121.0 34.0, -120.9 34.0, -120.9 34.1, -121.0 34.1, -121.0 34.0)))'

    def test_city_region_matches_by_mailing_city_even_outside_the_boundary(self):
        city = make(Region.Type.CITY, 'Bakersfield', self.FAR_AWAY)
        set_city(self.small, 'Bakersfield')
        assert self.names(area=areas.RegionArea(city)) == ['SMALL DAIRY']

    def test_cdp_region_matches_by_mailing_city_too(self):
        cdp = make(Region.Type.CDP, 'Riverdale', self.FAR_AWAY)
        # BIG and SMALL both default to 'Riverdale'.
        assert self.names(area=areas.RegionArea(cdp)) == ['BIG DAIRY', 'SMALL DAIRY']

    def test_urban_area_is_point_only(self):
        # An urban area never matches by name: BIG's point is inside, SMALL's
        # mailing city 'Riverdale' matches the name but its point is not.
        urban = make(Region.Type.URBAN_AREA, 'Riverdale', AROUND_PLANT)
        assert self.names(area=areas.RegionArea(urban)) == ['BIG DAIRY']

    def test_an_aliased_mailing_city_counts_in_its_cdp(self):
        # CADD's "Hilmar" is the Census's "Hilmar-Irwin" (cities.CITY_ALIASES).
        cdp = make(Region.Type.CDP, 'Hilmar-Irwin', self.FAR_AWAY)
        set_city(self.small, 'Hilmar')
        assert self.names(area=areas.RegionArea(cdp)) == ['SMALL DAIRY']

    def test_a_cdp_named_like_a_city_does_not_take_its_mailing_city(self):
        # The resolver prefers the CITY, so only the city counts the dairy by name.
        city = make(Region.Type.CITY, 'Bakersfield', self.FAR_AWAY)
        cdp = make(Region.Type.CDP, 'Bakersfield', self.FAR_AWAY)
        set_city(self.small, 'Bakersfield')
        assert self.names(area=areas.RegionArea(city)) == ['SMALL DAIRY']
        assert self.names(area=areas.RegionArea(cdp)) == []

    def test_a_dairy_with_neither_the_city_nor_the_point_does_not_match(self):
        city = make(Region.Type.CITY, 'Hanford', self.FAR_AWAY)
        assert self.names(area=areas.RegionArea(city)) == []

    def test_zip_region_stays_point_only_even_when_the_name_matches(self):
        Region.objects.filter(type=Region.Type.ZIPCODE).delete()
        # BIG and SMALL's city is 'Riverdale' (make_dairy's default), but
        # neither point falls in this boundary; a ZIP never matches by name.
        zipcode = make(Region.Type.ZIPCODE, 'Riverdale', self.FAR_AWAY)
        assert self.names(area=areas.RegionArea(zipcode)) == []

    def test_dairy_areas(self):
        Region.objects.filter(type__in=[Region.Type.ZIPCODE, Region.Type.CITY]).delete()
        tract = make(Region.Type.TRACT, 'T1', AROUND_PLANT)
        assert dairies.dairy_areas(self.big) == [self.fresno, tract]
        assert dairies.dairy_areas(self.small) == [self.kern]

    def test_dairy_areas_agrees_with_dairy_q_on_city_and_cdp(self):
        # SMALL's point is nowhere near this boundary; only its mailing city matches.
        city = make(Region.Type.CITY, 'Bakersfield', self.FAR_AWAY)
        cdp = make(Region.Type.CDP, 'Riverdale', self.FAR_AWAY)
        set_city(self.small, 'Bakersfield')
        small = Dairy.objects.get(pk=self.small.pk)
        assert city in dairies.dairy_areas(small)
        # BIG's mailing city is 'Riverdale', so the CDP match applies to it.
        assert cdp in dairies.dairy_areas(self.big)

    def test_dairy_areas_follows_an_alias(self):
        cdp = make(Region.Type.CDP, 'Hilmar-Irwin', self.FAR_AWAY)
        set_city(self.small, 'Hilmar')
        assert cdp in dairies.dairy_areas(Dairy.objects.get(pk=self.small.pk))

    def test_dairy_areas_lists_each_community_layer(self):
        # A city and an urban area of the same name are both listed, city
        # first; a region reached by point and by name is listed once.
        urban = make(Region.Type.URBAN_AREA, 'Bakersfield', AROUND_PLANT)
        city = make(Region.Type.CITY, 'Bakersfield', AROUND_PLANT)
        set_city(self.big, 'Bakersfield')
        result = dairies.dairy_areas(Dairy.objects.get(pk=self.big.pk))
        assert [r.pk for r in result].count(city.pk) == 1
        assert result.index(city) < result.index(urban)


class CountyEmissionsTests(DairyTestCase):
    def test_dairy_cattle_only(self):
        dairy_inventory(self.fresno, rog=2.0)
        # 2.0 tons/day x 365; silage (5.0) and feedlot cattle (1.0) are left out.
        assert dairies.county_emissions(2023, POLLUTANTS['rog']) == {self.fresno.pk: pytest.approx(730)}
        assert dairies.county_emissions(2023, POLLUTANTS['nox']) == {}

    def test_county_values(self):
        dairy_inventory(self.fresno, rog=2.0)
        rows = {row['slug']: row for row in dairies.county_values(2023, POLLUTANTS['rog'])}
        assert len(rows) == 8
        miles = areas.region_sq_miles(Region.Type.COUNTY)[self.fresno.pk]
        fresno = rows['fresno']
        assert fresno['id'] == self.fresno.sqid and fresno['name'] == 'Fresno County'
        assert fresno['emissions'] == pytest.approx(730)
        assert fresno['emissions_per_sq_mi'] == pytest.approx(730 / miles)
        assert fresno['mature_cows'] == 1300
        assert fresno['mature_cows_per_sq_mi'] == pytest.approx(1300 / miles)
        assert rows['kern']['emissions'] is None and rows['kern']['emissions_per_sq_mi'] is None
        assert rows['madera']['mature_cows'] == 0


class EmissionsTrendTests(DairyTestCase):
    def test_a_county_by_year_with_its_share(self):
        dairy_inventory(self.fresno, year=2022, rog=2.0)
        dairy_inventory(self.fresno, year=2023, rog=1.0)
        # Every source in the county: dairy cattle, silage (5.0) and feedlot cattle (1.0).
        rows = dairies.emissions_trend(POLLUTANTS['rog'], county=self.fresno)
        assert [row['year'] for row in rows] == [2022, 2023]
        assert rows[0]['value'] == pytest.approx(730)
        assert rows[0]['total'] == pytest.approx(8.0 * 365)
        assert rows[0]['share'] == pytest.approx(2.0 / 8.0)
        assert rows[1]['value'] == pytest.approx(365)
        assert rows[1]['share'] == pytest.approx(1.0 / 7.0)

    def test_every_covered_county_summed(self):
        dairy_inventory(self.fresno, year=2023, rog=2.0)
        dairy_inventory(self.kern, year=2023, rog=1.0)
        # Another source that isn't dairy cattle only moves the total.
        CountyInventory.objects.create(
            county=self.kern, year=2023, inventory=cepam.INVENTORY, source_type=CountyInventory.SourceType.MOBILE,
            eic='700-700-0000-0000', source_name='LIGHT DUTY PASSENGER', subcategory_name='GASOLINE', rog=4.0,
        )
        [row] = dairies.emissions_trend(POLLUTANTS['rog'])
        assert row['year'] == 2023
        assert row['value'] == pytest.approx(3.0 * 365)
        assert row['total'] == pytest.approx((8.0 + 7.0 + 4.0) * 365)
        assert row['share'] == pytest.approx(3.0 / 19.0)
        assert dairies.emissions_trend(POLLUTANTS['rog'], county=self.kern)[0]['share'] == pytest.approx(1.0 / 11.0)

    def test_pollutants_carb_doesnt_report_for_dairy_cattle(self):
        dairy_inventory(self.fresno, rog=2.0)
        assert dairies.emissions_trend(POLLUTANTS['nox'], county=self.fresno) == []
        benzene = toxic_pollutant({'pk': 1, 'slug': 'benzene', 'name': 'Benzene'})
        assert dairies.emissions_trend(benzene) == []

    def test_pm25_is_a_dairy_pollutant(self):
        dairy_inventory(self.fresno, year=2023, rog=2.0)
        CountyInventory.objects.filter(subcategory_name='DAIRY CATTLE').update(pm25=0.2)
        assert 'pm25' in dairies.POLLUTANT_KEYS
        assert dairies.county_emissions(2023, POLLUTANTS['pm25']) == {self.fresno.pk: pytest.approx(0.2 * 365)}
        [row] = dairies.emissions_trend(POLLUTANTS['pm25'], county=self.fresno)
        assert row['value'] == pytest.approx(0.2 * 365)
        scope, notes = dairies.resolve_scope({'pollutant': 'pm25'})
        assert scope.pollutant.key == 'pm25' and not notes

    def test_no_inventory(self):
        assert dairies.emissions_trend(POLLUTANTS['rog']) == []


class FlatSinceTests(TestCase):
    def test_the_first_year_of_the_unchanging_tail(self):
        points = [{'year': 2013, 'value': 3.0000001}, {'year': 2010, 'value': 4.0}, {'year': 2011, 'value': 3.0}, {'year': 2012, 'value': 3.0}]
        assert dairies.flat_since(points) == 2011

    def test_none_when_the_last_years_differ_or_there_is_one_year(self):
        assert dairies.flat_since([{'year': 2010, 'value': 3.0}, {'year': 2011, 'value': 4.0}]) is None
        assert dairies.flat_since([{'year': 2010, 'value': 3.0}]) is None
        assert dairies.flat_since([]) is None


class DigesterTrendTests(DairyTestCase):
    def test_counts_by_year(self):
        # BIG's digester (since 2019) runs both years; SMALL's shut down in 2021.
        assert dairies.digester_trend() == [{'year': 2022, 'digesters': 1}, {'year': 2023, 'digesters': 1}]
        assert dairies.digester_trend(county=self.kern) == [{'year': 2023, 'digesters': 0}]

    def test_an_unknown_start_counts_and_a_shutdown_stops(self):
        herds = {2022: {'milk_cows': 500}, 2023: {'milk_cows': 500}}
        make_dairy(4, 'UNKNOWN START', IN_KERN, self.kern, herds=herds, digesters=[(None, None)])
        make_dairy(5, 'SHUT IN 2023', IN_KERN, self.kern, herds=herds, digesters=[(2020, 2023)])
        # And one that opened after the herd years: never counted.
        make_dairy(6, 'NOT YET', IN_KERN, self.kern, herds=herds, digesters=[(2024, None)])
        assert dairies.digester_trend(county=self.kern) == [{'year': 2022, 'digesters': 2}, {'year': 2023, 'digesters': 1}]

    def test_an_area(self):
        area = areas.RegionArea(make(Region.Type.CITY, 'Somewhere', AROUND_PLANT))
        assert dairies.digester_trend(area=area) == [{'year': 2022, 'digesters': 1}, {'year': 2023, 'digesters': 1}]

    def test_chart_points_are_empty_without_any_digester(self):
        assert dairies.digester_chart_points(county=self.kern) == []
        assert len(dairies.digester_chart_points(county=self.fresno)) == 2


class ResolveScopeTests(DairyTestCase):
    def test_defaults_fall_back_quietly(self):
        scope, notes = dairies.resolve_scope({})
        assert (scope.year, scope.pollutant.key, scope.county, notes) == (2023, 'rog', None, [])

    def test_a_pollutant_dairies_dont_report(self):
        scope, notes = dairies.resolve_scope({'pollutant': 'nox'})
        assert scope.pollutant.key == 'rog'
        assert notes == ['Dairies report no NOx; showing ROG.']
        assert dairies.resolve_scope({'pollutant': 'bogus'})[1] == ['Dairies report no such pollutant; showing ROG.']
        assert dairies.resolve_scope({'pollutant': 'pm10'})[0].pollutant.key == 'pm10'

    def test_toxics(self):
        scope, notes = dairies.resolve_scope({'toxics': '1', 'pollutant': 'benzene'})
        assert scope.pollutant.key == 'rog' and not scope.toxics
        assert notes == ['Dairies report no toxic air contaminants; showing ROG.']

    def test_a_year_outside_cadd(self):
        for raw in ('2024', 'garbage'):
            scope, notes = dairies.resolve_scope({'year': raw})
            assert scope.year == 2023
            assert notes == ['CADD has herd data for 2022–2023; showing 2023.']
        assert dairies.resolve_scope({'year': '2022'})[0].year == 2022

    def test_county(self):
        assert dairies.resolve_scope({'county': 'kern'})[0].county == self.kern
        assert dairies.resolve_scope({'county': 'nowhere'})[0].county is None

    def test_no_data_yet(self):
        DairyHerd.objects.all().delete()
        dairies.clear_caches()
        scope, notes = dairies.resolve_scope({'year': '2023'})
        assert scope.year is None and notes == []


class MethaneTableTests(TestCase):
    """A Carbon Mapper source beside a dairy isn't tied to it: no annotation, filter or summary key."""
    fixtures = ['regions.yaml', 'emissions.yaml']

    def setUp(self):
        from camp.apps.emissions.tests.test_carbonmapper import NEAR_BOTH, row
        cache.clear()
        self.big, self.small, self.closed = make_dairies()
        carbonmapper.apply([row(name='a', lnglat=NEAR_BOTH, rate='120', unc='40')])

    def test_no_methane_on_the_table_or_summary(self):
        herd = next(herd for herd in dairies.table(2023) if herd.dairy.name == 'BIG DAIRY')
        assert not hasattr(herd, 'methane_kg_h')
        assert 'methane' not in dairies.summary(2023)
        assert 'methane_kg_h' not in dairies.TABLE_SORTS
