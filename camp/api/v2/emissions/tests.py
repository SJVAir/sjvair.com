import tempfile
from datetime import datetime, timedelta, timezone as dt_timezone
from decimal import Decimal
from unittest.mock import patch
from urllib.parse import urlencode

import pytest
from django.contrib.gis.geos import MultiPolygon, Point, Polygon
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from resticus.settings import api_settings

from camp.apps.emissions import areas, dairies, methane, stats, wells
from camp.apps.emissions.importers import carbonmapper
from camp.apps.emissions.models import DairyHerd, Digester, EmissionsRecord, Facility, MethanePlume, MethaneSource, SourceImport, ToxicEmission, ToxicPollutant, Well
from camp.apps.emissions.tests import publish_pm25
from camp.apps.emissions.tests.test_areas import AROUND_PLANT, make
from camp.apps.emissions.tests.test_carbonmapper import NEAR_BOTH, SAMPLE_PNG, plume_item, row
from camp.apps.emissions.tests.test_dairies import IN_KERN, dairy_inventory, make_dairies, set_city
from camp.apps.emissions.tests.test_wells import make_well
from camp.apps.regions.models import Boundary, Region


class FacilityListTests(TestCase):
    fixtures = ['regions.yaml', 'emissions.yaml']

    def names(self, **params):
        response = self.client.get(reverse('api:v2:emissions:list'), params)
        assert response.status_code == 200
        return [row['name'] for row in response.json()['data']]

    def test_defaults_to_the_latest_year(self):
        response = self.client.get(reverse('api:v2:emissions:list'))
        data = response.json()['data']
        assert {row['name'] for row in data} == {'TEST PLANT', 'TEST GAS STATION', 'TEST CEMENT'}
        assert {row['emissions']['year'] for row in data} == {2024}

    def test_specific_year(self):
        assert set(self.names(year=2023)) == {'TEST PLANT', 'TEST GAS STATION'}

    def test_invalid_year_returns_empty_list(self):
        assert self.names(year='garbage') == []

    def test_sources(self):
        assert set(self.names(sources='major')) == {'TEST PLANT', 'TEST CEMENT'}
        assert self.names(sources='minor') == ['TEST GAS STATION']

    def test_region_filters(self):
        assert self.names(county='fresno') == ['TEST PLANT']
        assert self.names(city='fresno') == ['TEST PLANT']
        assert self.names(zipcode='93728') == ['TEST PLANT']

    def test_carries_district_and_total_pm(self):
        response = self.client.get(reverse('api:v2:emissions:list'), {'county': 'fresno'})
        row = response.json()['data'][0]
        assert row['air_district'] == 'San Joaquin Valley APCD'
        assert row['emissions']['pm'] is not None
        assert float(row['emissions']['pm25']) == 0.9  # TEST PLANT's 2024 PM2.5

    def test_excludes_facilities_without_a_point(self):
        Facility.objects.filter(name='TEST PLANT').update(point=None)
        assert 'TEST PLANT' not in self.names()

    def test_blank_year_defaults_to_the_latest_year(self):
        response = self.client.get(reverse('api:v2:emissions:list'), {'year': ''})
        data = response.json()['data']
        assert {row['name'] for row in data} == {'TEST PLANT', 'TEST GAS STATION', 'TEST CEMENT'}
        assert {row['emissions']['year'] for row in data} == {2024}

    def test_facility_without_a_record_in_the_requested_year_is_excluded(self):
        # TEST CEMENT has no 2023 record.
        assert 'TEST CEMENT' not in self.names(year=2023)

    def test_blank_year_does_not_500_when_a_pointed_facility_has_no_records_at_all(self):
        sju = Facility.objects.get(name='TEST PLANT').air_district
        Facility.objects.create(
            county_code=10, air_district=sju, facid=99, name='TEST NO RECORDS',
            point=Point(-119.787, 36.737), county_id=3,
        )
        response = self.client.get(reverse('api:v2:emissions:list'), {'year': ''})
        assert response.status_code == 200
        assert 'TEST NO RECORDS' not in [row['name'] for row in response.json()['data']]


class YearListTests(TestCase):
    fixtures = ['regions.yaml', 'emissions.yaml']

    def test_distinct_years_descending(self):
        response = self.client.get(reverse('api:v2:emissions:years'))
        assert response.json()['data'] == [2024, 2023]

    def test_empty(self):
        EmissionsRecord.objects.all().delete()
        response = self.client.get(reverse('api:v2:emissions:years'))
        assert response.json()['data'] == []


class FacilityDetailTests(TestCase):
    fixtures = ['regions.yaml', 'emissions.yaml']

    def test_full_history_newest_first(self):
        facility = Facility.objects.get(name='TEST PLANT')
        response = self.client.get(reverse('api:v2:emissions:detail', kwargs={'facility_id': facility.sqid}))
        data = response.json()['data']
        assert data['name'] == 'TEST PLANT'
        assert [row['year'] for row in data['emissions']] == [2024, 2023]

    def test_unknown_sqid_is_404(self):
        response = self.client.get(reverse('api:v2:emissions:detail', kwargs={'facility_id': 'doesnotexist'}))
        assert response.status_code == 404


class FacilityGeoJSONTests(TestCase):
    fixtures = ['regions.yaml', 'emissions.yaml']

    def setUp(self):
        cache.clear()
        publish_pm25()

    def features(self, **params):
        response = self.client.get(reverse('api:v2:emissions:geojson'), params)
        assert response.status_code == 200
        return response.json()['features']

    def test_scope(self):
        features = self.features(pollutant='nox')
        assert [f['properties']['name'] for f in features] == ['TEST CEMENT', 'TEST PLANT']
        cement = features[0]
        assert cement['geometry'] == {'type': 'Point', 'coordinates': [-118.17, 35.05]}
        assert cement['properties']['value'] == 100.0
        assert cement['properties']['rank'] == 1
        assert cement['properties']['sector'] == 'Cement, concrete & minerals'
        assert cement['properties']['id'] == Facility.objects.get(name='TEST CEMENT').sqid

    def test_display_name_is_added_alongside_the_raw_name(self):
        # name stays CARB's raw text (the public API contract); display_name
        # is the title-cased one the map popups show.
        by_name = {f['properties']['name']: f['properties'] for f in self.features()}
        assert by_name['TEST CEMENT']['display_name'] == 'Test Cement'
        assert by_name['TEST PLANT']['display_name'] == 'Test Plant'

    def test_collection_properties(self):
        response = self.client.get(reverse('api:v2:emissions:geojson'), {'toxics': 1, 'pollutant': 'benzene'})
        body = response.json()
        assert body['properties'] == {'year': 2024, 'pollutant': 'benzene', 'label': 'Benzene', 'unit': 'lbs', 'compare': None}
        plant = [f for f in body['features'] if f['properties']['name'] == 'TEST PLANT'][0]
        assert plant['properties']['value'] == 2.0

    def test_default_pollutant_is_pm25(self):
        body = self.client.get(reverse('api:v2:emissions:geojson')).json()
        assert body['properties']['pollutant'] == 'pm25'

    def test_an_import_retires_the_cached_response(self):
        url = reverse('api:v2:emissions:geojson')
        assert self.client.get(url)['X-Cache-Status'] == 'MISS'
        assert self.client.get(url)['X-Cache-Status'] == 'HIT'
        stats.clear_caches()
        assert self.client.get(url)['X-Cache-Status'] == 'MISS'

    def test_default_pollutant_is_nox_for_a_year_without_pm25(self):
        EmissionsRecord.objects.update(pm25=None)
        cache.clear()
        body = self.client.get(reverse('api:v2:emissions:geojson')).json()
        assert body['properties']['pollutant'] == 'nox'

    def test_compare(self):
        response = self.client.get(reverse('api:v2:emissions:geojson'), {'year': 2024, 'compare': 2023, 'pollutant': 'nox'})
        body = response.json()
        assert body['properties']['compare'] == 2023
        by_name = {f['properties']['name']: f['properties'] for f in body['features']}
        # TEST PLANT has a 2023 record; TEST CEMENT doesn't (test_specific_year).
        assert by_name['TEST PLANT']['value_prev'] is not None
        assert by_name['TEST CEMENT']['value_prev'] is None

    def test_compare_ignores_the_scope_year_and_an_unloaded_year(self):
        for bad in (2024, 1999, 'garbage'):
            response = self.client.get(reverse('api:v2:emissions:geojson'), {'year': 2024, 'compare': bad})
            body = response.json()
            assert body['properties']['compare'] is None
            assert all('value_prev' not in f['properties'] for f in body['features'])

    def test_compare_with_a_sector_filter(self):
        response = self.client.get(reverse('api:v2:emissions:geojson'), {'year': 2024, 'compare': 2023, 'sector': 'glass', 'pollutant': 'nox'})
        body = response.json()
        assert [f['properties']['name'] for f in body['features']] == ['TEST PLANT']
        assert body['features'][0]['properties']['value_prev'] == 3.0

    def test_compare_below_the_small_baseline_floor_is_not_comparable(self):
        # TEST CEMENT reported 0 NOx in 2023: too small a baseline for a
        # percent change to mean anything (stats.SMALL_BASELINE_FLOOR).
        EmissionsRecord.objects.create(facility=Facility.objects.get(name='TEST CEMENT'), year=2023, nox='0')
        response = self.client.get(reverse('api:v2:emissions:geojson'), {'year': 2024, 'compare': 2023, 'pollutant': 'nox'})
        body = response.json()
        cement = [f for f in body['features'] if f['properties']['name'] == 'TEST CEMENT'][0]
        assert cement['properties']['value_prev'] is None

    def test_compare_below_the_floor_with_a_nonzero_baseline(self):
        # 0.5 tons NOx in 2023 is nonzero but still under the 1.0 ton/yr
        # floor (unlike the all-zero case above).
        EmissionsRecord.objects.create(facility=Facility.objects.get(name='TEST CEMENT'), year=2023, nox='0.5')
        response = self.client.get(reverse('api:v2:emissions:geojson'), {'year': 2024, 'compare': 2023, 'pollutant': 'nox'})
        body = response.json()
        cement = [f for f in body['features'] if f['properties']['name'] == 'TEST CEMENT'][0]
        assert cement['properties']['value_prev'] is None

    def test_compare_floor_uses_the_toxics_lbs_threshold(self):
        # Toxics floor at 1 lb/yr, not the criteria pollutants' 1 ton/yr:
        # 0.5 lbs is under it, 5 lbs clears it.
        plant = Facility.objects.get(name='TEST PLANT')
        benzene = ToxicPollutant.objects.get(slug='benzene')
        ToxicEmission.objects.filter(facility=plant, year=2023, pollutant=benzene).update(lbs='0.5')
        response = self.client.get(
            reverse('api:v2:emissions:geojson'), {'year': 2024, 'compare': 2023, 'toxics': 1, 'pollutant': 'benzene'})
        body = response.json()
        assert body['properties']['unit'] == 'lbs'
        plant_props = [f for f in body['features'] if f['properties']['name'] == 'TEST PLANT'][0]['properties']
        assert plant_props['value_prev'] is None

        ToxicEmission.objects.filter(facility=plant, year=2023, pollutant=benzene).update(lbs='5')
        cache.clear()
        response = self.client.get(
            reverse('api:v2:emissions:geojson'), {'year': 2024, 'compare': 2023, 'toxics': 1, 'pollutant': 'benzene'})
        plant_props = [f for f in response.json()['features'] if f['properties']['name'] == 'TEST PLANT'][0]['properties']
        assert plant_props['value_prev'] == 5.0

    def test_weighted_measure_is_a_share(self):
        data = self.client.get(reverse('api:v2:emissions:geojson'), {'toxics': '1', 'minor': '1'}).json()
        assert data['properties']['unit'] == 'share' and data['properties']['pollutant'] == 'cancer'
        values = {f['properties']['name']: f['properties']['value'] for f in data['features']}
        assert abs(sum(values.values()) - 1.0) < 1e-9 and values['TEST CEMENT'] > 0.9
        old = self.client.get(reverse('api:v2:emissions:geojson'), {'toxics': '1', 'pollutant': 'benzene'}).json()
        assert old['properties']['unit'] == 'lbs' and old['properties']['pollutant'] == 'benzene'

    def test_filters(self):
        assert len(self.features(minor=1)) == 3
        assert [f['properties']['name'] for f in self.features(sector='glass')] == ['TEST PLANT']
        assert [f['properties']['name'] for f in self.features(county='fresno')] == ['TEST PLANT']

    def test_facilities_without_a_point_are_left_out(self):
        Facility.objects.filter(name='TEST PLANT').update(point=None)
        assert [f['properties']['name'] for f in self.features()] == ['TEST CEMENT']

    def test_ammonia_in_tons(self):
        body = self.client.get(reverse('api:v2:emissions:geojson'), {'pollutant': 'nh3'}).json()
        assert body['properties']['pollutant'] == 'nh3' and body['properties']['unit'] == 'tons'
        values = {f['properties']['name']: f['properties']['value'] for f in body['features']}
        assert values['TEST PLANT'] == 0.05 and values['TEST CEMENT'] is None


class DistrictListTests(TestCase):
    fixtures = ['regions.yaml', 'emissions.yaml']

    def test_districts_with_facilities_and_boundaries(self):
        cache.clear()
        sju = Region.objects.get(pk=9001)
        sju.boundary = Boundary.objects.create(
            region=sju, version='test',
            geometry=MultiPolygon(Polygon.from_bbox((-121, 35, -118, 38)), srid=4326),
        )
        sju.save(update_fields=['boundary'])
        response = self.client.get(reverse('api:v2:emissions:districts'))
        features = response.json()['features']
        assert [f['properties']['code'] for f in features] == ['SJU']
        assert features[0]['properties']['name'] == 'San Joaquin Valley APCD'
        assert features[0]['geometry']['type'] in ('Polygon', 'MultiPolygon')


class AreaValuesEndpointTests(TestCase):
    fixtures = ['regions.yaml', 'emissions.yaml']

    def setUp(self):
        cache.clear()
        publish_pm25()

    def test_county_values(self):
        response = self.client.get(reverse('api:v2:emissions:areas'), {'level': 'county', 'year': '2024'})
        assert response.status_code == 200
        data = response.json()
        assert data['level'] == 'county' and data['unit'] == 'tons'
        assert {area['facilities'] for area in data['areas']} >= {1}
        assert set(data['areas'][0]) == {'id', 'facilities', 'total', 'per_sq_mi', 'per_1k_residents'}

    def test_level_is_required_and_checked(self):
        assert self.client.get(reverse('api:v2:emissions:areas')).status_code == 400
        assert self.client.get(reverse('api:v2:emissions:areas'), {'level': 'mtrs'}).status_code == 400

    def test_an_import_retires_the_cached_response(self):
        url = reverse('api:v2:emissions:areas')
        assert self.client.get(url, {'level': 'county'})['X-Cache-Status'] == 'MISS'
        assert self.client.get(url, {'level': 'county'})['X-Cache-Status'] == 'HIT'
        stats.clear_caches()
        assert self.client.get(url, {'level': 'county'})['X-Cache-Status'] == 'MISS'

    def test_the_body_names_the_year_and_pollutant_it_resolved(self):
        url = reverse('api:v2:emissions:areas')
        body = self.client.get(url, {'level': 'county'}).json()
        assert (body['year'], body['pollutant']) == (2024, 'pm25')
        body = self.client.get(url, {'level': 'county', 'year': 2023}).json()
        assert (body['year'], body['pollutant']) == (2023, 'nox')

    def test_default_pollutant_is_pm25(self):
        url = reverse('api:v2:emissions:areas')
        default = self.client.get(url, {'level': 'county'}).json()
        assert default == self.client.get(url, {'level': 'county', 'pollutant': 'pm25'}).json()
        assert default != self.client.get(url, {'level': 'county', 'pollutant': 'nox'}).json()

    def test_compare(self):
        response = self.client.get(reverse('api:v2:emissions:areas'), {'level': 'county', 'year': '2024', 'compare': '2023', 'pollutant': 'nox'})
        data = response.json()
        assert data['compare'] == 2023
        fresno = Region.objects.get(type=Region.Type.COUNTY, slug='fresno')
        area = next(a for a in data['areas'] if a['id'] == fresno.sqid)
        assert {'total_prev', 'per_sq_mi_prev', 'per_1k_residents_prev'} <= set(area)
        # TEST PLANT, Fresno's only facility here, reported 3.0 tons NOx in
        # 2023 -- the compared year's sum.
        assert area['total_prev'] == 3.0

    def test_compare_below_the_small_baseline_floor_is_not_comparable(self):
        # Kern's compared-year (2023) NOx sum is 0 (TEST CEMENT has no 2023
        # record; TEST GAS STATION's does, but reports rog/tog, not nox) --
        # too small a baseline for a percent change to mean anything.
        response = self.client.get(reverse('api:v2:emissions:areas'), {'level': 'county', 'year': '2024', 'compare': '2023', 'pollutant': 'nox'})
        data = response.json()
        kern = Region.objects.get(type=Region.Type.COUNTY, slug='kern')
        area = next(a for a in data['areas'] if a['id'] == kern.sqid)
        assert area['total'] == 100.0
        assert area['total_prev'] is None

    def test_compare_below_the_floor_with_a_nonzero_baseline(self):
        # 0.5 tons NOx in 2023 is nonzero but still under the 1.0 ton/yr floor.
        EmissionsRecord.objects.create(facility=Facility.objects.get(name='TEST CEMENT'), year=2023, nox='0.5')
        response = self.client.get(reverse('api:v2:emissions:areas'), {'level': 'county', 'year': '2024', 'compare': '2023', 'pollutant': 'nox'})
        data = response.json()
        kern = Region.objects.get(type=Region.Type.COUNTY, slug='kern')
        area = next(a for a in data['areas'] if a['id'] == kern.sqid)
        assert area['total_prev'] is None

    def test_compare_floor_uses_the_toxics_lbs_threshold(self):
        # Fresno's only facility here (TEST PLANT) at a toxics floor of 1
        # lb/yr, not the criteria pollutants' 1 ton/yr: 0.5 lbs is under it,
        # 5 lbs clears it.
        plant = Facility.objects.get(name='TEST PLANT')
        fresno = Region.objects.get(type=Region.Type.COUNTY, slug='fresno')
        benzene = ToxicPollutant.objects.get(slug='benzene')
        ToxicEmission.objects.filter(facility=plant, year=2023, pollutant=benzene).update(lbs='0.5')
        response = self.client.get(
            reverse('api:v2:emissions:areas'),
            {'level': 'county', 'year': '2024', 'compare': '2023', 'toxics': 1, 'pollutant': 'benzene'})
        data = response.json()
        assert data['unit'] == 'lbs'
        area = next(a for a in data['areas'] if a['id'] == fresno.sqid)
        assert area['total_prev'] is None

        ToxicEmission.objects.filter(facility=plant, year=2023, pollutant=benzene).update(lbs='5')
        cache.clear()
        response = self.client.get(
            reverse('api:v2:emissions:areas'),
            {'level': 'county', 'year': '2024', 'compare': '2023', 'toxics': 1, 'pollutant': 'benzene'})
        area = next(a for a in response.json()['areas'] if a['id'] == fresno.sqid)
        assert area['total_prev'] == 5.0

    def test_weighted_measure_is_a_share(self):
        response = self.client.get(reverse('api:v2:emissions:areas'), {'level': 'county', 'toxics': '1', 'minor': '1'})
        data = response.json()
        assert data['unit'] == 'share'
        assert abs(sum(area['total'] for area in data['areas']) - 1.0) < 1e-9

    def test_compare_ignores_the_scope_year(self):
        response = self.client.get(reverse('api:v2:emissions:areas'), {'level': 'county', 'year': '2024', 'compare': '2024'})
        data = response.json()
        assert data['compare'] is None and 'total_prev' not in data['areas'][0]


class DairyEndpointTests(TestCase):
    fixtures = ['regions.yaml', 'emissions.yaml']

    def setUp(self):
        cache.clear()
        self.big, self.small, self.closed = make_dairies()
        self.fresno = Region.objects.get(type=Region.Type.COUNTY, slug='fresno')

    def get(self, name, params=None, **kwargs):
        return self.client.get(reverse(f'api:v2:emissions:{name}', kwargs=kwargs or None), params or {})

    def test_geojson(self):
        response = self.get('dairy-geojson')
        assert response.status_code == 200
        body = response.json()
        assert body['properties'] == {'year': 2023, 'size_classes': dairies.size_classes()}
        assert [size['key'] for size in body['properties']['size_classes']] == ['large', 'medium', 'small']
        features = body['features']
        assert [f['properties']['name'] for f in features] == ['BIG DAIRY', 'SMALL DAIRY']
        big = features[0]
        assert big['id'] == self.big.sqid
        assert big['geometry'] == {'type': 'Point', 'coordinates': [-119.785, 36.735]}
        assert big['properties'] == {
            'id': self.big.sqid, 'name': 'BIG DAIRY', 'mature_cows': 1300, 'other_cattle': 300,
            'size_class': 'large', 'digester': True, 'county': 'fresno',
        }
        small = features[1]['properties']
        assert (small['size_class'], small['mature_cows'], small['other_cattle'], small['digester']) == ('small', 100, 50, False)

    def test_geojson_leaves_out_empty_herds(self):
        names = [f['properties']['name'] for f in self.get('dairy-geojson', {'year': 2023}).json()['features']]
        assert 'CLOSED DAIRY' not in names
        assert [f['properties']['name'] for f in self.get('dairy-geojson', {'year': 2022}).json()['features']] == ['BIG DAIRY']

    def test_an_invalid_year_is_a_400(self):
        for year in ('1999', 'x'):
            response = self.get('dairy-geojson', {'year': year})
            assert response.status_code == 400 and 'error' in response.json()
            assert self.get('dairy-counties', {'year': year}).status_code == 400
            assert self.get('dairy-detail', {'year': year}, sqid=self.big.sqid).status_code == 400

    def test_cached_until_a_reimport(self):
        assert self.get('dairy-geojson')['X-Cache-Status'] == 'MISS'
        assert self.get('dairy-geojson')['X-Cache-Status'] == 'HIT'
        dairies.clear_caches()
        assert self.get('dairy-geojson')['X-Cache-Status'] == 'MISS'

    def test_region_narrows_by_the_same_rule_as_the_table(self):
        # Plantville's boundary holds BIG DAIRY by point; SMALL DAIRY (Kern)
        # counts in it by mailing city, though its point is far outside.
        cdp = make(Region.Type.CDP, 'Plantville', AROUND_PLANT)
        set_city(self.small, 'Plantville')
        dairies.clear_caches()
        names = [f['properties']['name'] for f in self.get('dairy-geojson', {'region': cdp.sqid}).json()['features']]
        assert names == [herd.dairy.name for herd in dairies.table(2023, area=areas.RegionArea(cdp))]
        assert set(names) == {'BIG DAIRY', 'SMALL DAIRY'}
        county = self.get('dairy-geojson', {'region': self.fresno.sqid}).json()['features']
        assert [f['properties']['name'] for f in county] == ['BIG DAIRY']

    def test_a_point_narrows_to_its_radius(self):
        near = self.get('dairy-geojson', {'lat': '36.737', 'lng': '-119.787', 'radius': '1'}).json()['features']
        assert [f['properties']['name'] for f in near] == ['BIG DAIRY']

    def test_unknown_region_and_bad_point_are_400(self):
        retired = make(Region.Type.TRACT, '06019000199', AROUND_PLANT, version='2010')
        for params in ({'region': 'nope'}, {'region': retired.sqid}, {'lat': 'x', 'lng': '1'},
                       {'lat': '36.7', 'lng': '-119.7', 'radius': '2'}, {'lat': '91', 'lng': '0'}):
            response = self.get('dairy-geojson', params)
            assert response.status_code == 400 and 'error' in response.json(), params

    def test_area_responses_are_cached_apart(self):
        cdp = make(Region.Type.CDP, 'Plantville', AROUND_PLANT)
        assert self.get('dairy-geojson', {'region': cdp.sqid})['X-Cache-Status'] == 'MISS'
        assert self.get('dairy-geojson', {'region': cdp.sqid})['X-Cache-Status'] == 'HIT'
        assert self.get('dairy-geojson')['X-Cache-Status'] == 'MISS'
        dairies.clear_caches()
        assert self.get('dairy-geojson', {'region': cdp.sqid})['X-Cache-Status'] == 'MISS'

    def test_counties(self):
        dairy_inventory(self.fresno, rog=2.0)
        response = self.get('dairy-counties', {'year': 2023, 'pollutant': 'rog', 'measure': 'mature_cows'})
        assert response.status_code == 200
        body = response.json()
        assert (body['pollutant'], body['label'], body['unit'], body['measure']) == ('rog', 'ROG', 'tons', 'mature_cows')
        assert body['source'] == 'CARB county inventory, dairy cattle: animals and manure only, not feed or silage'
        assert len(body['counties']) == 8
        fresno = next(row for row in body['counties'] if row['slug'] == 'fresno')
        assert set(fresno) == {'id', 'slug', 'name', 'emissions', 'emissions_per_sq_mi', 'mature_cows', 'mature_cows_per_sq_mi', 'dairies', 'value'}
        assert fresno['dairies'] == 1 and body['level'] == 'county' and body['areas'] == body['counties']
        assert fresno['emissions'] == pytest.approx(730)
        assert fresno['value'] == fresno['mature_cows'] == 1300
        assert self.get('dairy-counties')['X-Cache-Status'] == 'MISS'
        assert self.get('dairy-counties').json()['pollutant'] == 'rog'

    def test_areas_by_level(self):
        # A finer level: each area with a herd, by where the dairy is; no emissions (CARB's is by county).
        body = self.get('dairy-areas', {'year': 2023, 'pollutant': 'rog', 'level': 'zipcode'}).json()
        assert body['level'] == 'zipcode' and 'counties' not in body
        assert all(row['emissions'] is None and row['dairies'] >= 1 for row in body['areas'])
        assert sum(row['mature_cows'] for row in body['areas']) <= 1400
        assert self.get('dairy-areas', {'level': 'nope'}).status_code == 400

    def test_counties_reject_what_dairies_dont_report(self):
        for params in ({'pollutant': 'nox'}, {'pollutant': 'benzene'}, {'measure': 'bogus'}):
            response = self.get('dairy-counties', params)
            assert response.status_code == 400 and 'error' in response.json(), params

    def test_counties_accept_pm25(self):
        dairy_inventory(self.fresno, rog=2.0)
        response = self.get('dairy-counties', {'year': 2023, 'pollutant': 'pm25'})
        assert response.status_code == 200
        assert response.json()['pollutant'] == 'pm25'
        # The 400 for a pollutant dairies don't report lists pm25 among the choices.
        assert 'pm25' in self.get('dairy-counties', {'pollutant': 'nox'}).json()['error']

    def test_detail(self):
        DairyHerd.objects.filter(dairy=self.big, year=2023).update(milk_cows_ref_code='2a')
        response = self.get('dairy-detail', sqid=self.big.sqid)
        assert response.status_code == 200
        body = response.json()
        assert (body['id'], body['name'], body['county'], body['year']) == (self.big.sqid, 'BIG DAIRY', 'Fresno County', 2023)
        assert body['address'] == {'street': '1 Dairy Rd', 'city': 'Riverdale', 'zipcode': '93656'}
        herd = body['herd']
        assert (herd['mature_cows'], herd['other_cattle'], herd['size_class'], herd['size_label']) == (1300, 300, 'large', 'Large')
        assert set(herd) == {'mature_cows', 'other_cattle', 'size_class', 'size_label', 'classes'}
        classes = {row['key']: row for row in body['herd']['classes']}
        assert classes['milk_cows'] == {'key': 'milk_cows', 'label': 'Milk cows', 'count': 1100, 'estimated': True}
        assert classes['dry_cows']['estimated'] is False
        assert classes['beef_cattle']['count'] is None
        assert body['digesters'] == [{'operational_year': 2019, 'shutdown_year': None, 'source': 'DDRDP', 'operating': True}]
        assert body['areas'][0] == {'label': 'Fresno County', 'url': self.fresno.get_emissions_url()}

    def test_detail_with_an_unknown_digester_start_year(self):
        # A handful of CADD's AgSTAR digesters carry no recorded start year.
        Digester.objects.create(dairy=self.big, operational_year=None, shutdown_year=None, source='AgSTAR')
        body = self.get('dairy-detail', sqid=self.big.sqid).json()
        digester = next(d for d in body['digesters'] if d['source'] == 'AgSTAR')
        assert digester == {'operational_year': None, 'shutdown_year': None, 'source': 'AgSTAR', 'operating': True}

    def test_detail_in_a_year_without_a_herd(self):
        body = self.get('dairy-detail', {'year': 2022}, sqid=self.small.sqid).json()
        assert body['herd'] is None
        # SMALL's digester shut down in 2021.
        assert body['digesters'] == [{'operational_year': 2015, 'shutdown_year': 2021, 'source': 'DDRDP', 'operating': False}]
        assert self.get('dairy-detail', sqid='doesnotexist').status_code == 404

    def test_no_data_yet_is_empty_not_an_error(self):
        DairyHerd.objects.all().delete()
        dairies.clear_caches()
        response = self.get('dairy-geojson')
        assert response.status_code == 200 and response.json()['features'] == []
        assert self.get('dairy-counties').status_code == 200

    def test_detail_attributes_no_methane(self):
        # A Carbon Mapper source beside the dairy isn't tied to it.
        from camp.apps.emissions.importers import carbonmapper
        from camp.apps.emissions.tests.test_carbonmapper import NEAR_BOTH, row
        carbonmapper.apply([row(name='a', lnglat=NEAR_BOTH, rate='120', unc='40')])
        assert 'methane' not in self.get('dairy-detail', sqid=self.big.sqid).json()

    def test_detail_carries_grants(self):
        from camp.apps.emissions.importers import ddrdp
        grant_row = dict(
            project_name='Big Dairy Digester', dairy_name='Big Dairy', city='Riverdale', county='Fresno',
            developer='Dev Co', grant_amount=Decimal('1500000'), end_use='Pipeline injection',
            est_reduction_tco2e=12000.0, awarded=None, operational=None,
        )
        ddrdp.apply(ddrdp.match([grant_row]), '2026-06-27')
        assert self.get('dairy-detail', sqid=self.big.sqid).json()['grants'] == [{
            'project_name': 'Big Dairy Digester', 'amount': 1500000.0, 'awarded_year': None,
            'end_use': 'Pipeline injection', 'reduction': 12000.0,
        }]
        assert self.get('dairy-detail', sqid=self.small.sqid).json()['grants'] == []


class WellEndpointTests(TestCase):
    fixtures = ['regions.yaml', 'emissions.yaml']

    def setUp(self):
        cache.clear()
        kern = Region.objects.get(type=Region.Type.COUNTY, slug='kern')
        self.active = make_well('0402900001', IN_KERN, kern, spud_date='2015-03-04')
        self.idle = make_well('0402900002', (IN_KERN[0] + 0.001, IN_KERN[1]), kern, status='Idle', hpz='Verified HPZ', directional=True)

    def test_geojson_is_compact_rows(self):
        response = self.client.get(reverse('api:v2:emissions:wells-geojson'))
        assert response.status_code == 200 and response['Content-Type'] == 'application/json'
        body = response.json()
        assert body['imported'] is None and body['statuses'] == ['Active', 'Idle', 'New']
        by_id = {row[0]: row for row in body['wells']}
        assert by_id[self.idle.sqid] == [self.idle.sqid, round(IN_KERN[0] + 0.001, 5), IN_KERN[1], 1, 1]
        assert by_id[self.active.sqid][3:] == [0, 0]

    def test_geojson_cache_follows_the_wells_generation_and_holds_compressed_bytes(self):
        assert len(self.client.get(reverse('api:v2:emissions:wells-geojson')).json()['wells']) == 2
        assert isinstance(cache.get(wells.key('geojson', 'valley')), bytes)  # zlib: small enough for memcached
        Well.objects.filter(pk=self.idle.pk).delete()
        assert len(self.client.get(reverse('api:v2:emissions:wells-geojson')).json()['wells']) == 2
        wells.clear_caches()
        assert len(self.client.get(reverse('api:v2:emissions:wells-geojson')).json()['wells']) == 1

    def test_areas(self):
        from camp.apps.regions.models import Region
        kern = Region.objects.get(type=Region.Type.COUNTY, slug='kern')
        body = self.client.get(reverse('api:v2:emissions:wells-areas'), {'level': 'county'}).json()
        assert body['level'] == 'county' and body['unit'] == 'wells'
        row = next(area for area in body['areas'] if area['id'] == kern.sqid)
        assert (row['wells'], row['active'], row['hpz'], row['hpz_share']) == (2, 1, 1, 0.5)
        assert row['per_sq_mi'] > 0
        # The table's filters narrow it, as they do the map's wells.
        idle = self.client.get(reverse('api:v2:emissions:wells-areas'), {'level': 'county', 'status': 'Idle'}).json()
        assert next(area for area in idle['areas'] if area['id'] == kern.sqid)['wells'] == 1
        assert self.client.get(reverse('api:v2:emissions:wells-areas'), {'level': 'nope'}).status_code == 400

    def test_detail(self):
        body = self.client.get(reverse('api:v2:emissions:well-detail', args=[self.idle.sqid])).json()
        assert body == {
            'id': self.idle.sqid, 'api': '0402900002', 'label': 'TEST LEASE 02', 'lease_name': 'TEST LEASE', 'well_number': '02',
            'status': 'Idle', 'well_type': 'Oil & Gas', 'operator': 'TEST OIL LLC', 'field': 'Test Field', 'county': 'Kern County',
            'spud_year': None, 'in_hpz': 'Verified HPZ', 'directional': True,
            'url': 'https://wellstar-public.conservation.ca.gov/Well/Well/Detail?api=0402900002',
            'map_url': self.idle.well_finder_url,
        }
        assert self.client.get(reverse('api:v2:emissions:well-detail', args=[self.active.sqid])).json()['spud_year'] == 2015
        assert self.client.get(reverse('api:v2:emissions:well-detail', args=['nope'])).status_code == 404


class MethaneEndpointTests(TestCase):
    """
    /api/2.0/emissions/methane/: what used to be the same-origin-only
    /tools/emissions/methane/geojson/ (test_methane.py's ViewTests), now
    public, plus the source plumes endpoint the map's popup stepper reads.
    """
    fixtures = ['regions.yaml', 'emissions.yaml']

    def setUp(self):
        cache.clear()
        self.tmp = tempfile.mkdtemp()
        self._media_root = override_settings(MEDIA_ROOT=self.tmp)
        self._media_root.enable()
        self.addCleanup(self._media_root.disable)
        carbonmapper.apply([row(name='near', lnglat=NEAR_BOTH)])
        self.source = MethaneSource.objects.get(source_name='near')

    def test_geojson_is_lean(self):
        response = self.client.get(reverse('api:v2:emissions:methane-geojson'))
        assert response.status_code == 200
        body = response.json()
        assert body['type'] == 'FeatureCollection' and len(body['features']) == 1
        # Attribution is on the pages and the map, not repeated in the payload.
        assert set(body['properties']) == {'sources', 'imported'}

    def test_geojson_is_404_before_any_import(self):
        MethaneSource.objects.all().delete()
        from camp.apps.emissions.models import SourceImport
        SourceImport.objects.filter(source='carbon-mapper').delete()
        methane.clear_caches()
        assert self.client.get(reverse('api:v2:emissions:methane-geojson')).status_code == 404

    def test_geojson_cache_follows_the_methane_generation(self):
        assert self.client.get(reverse('api:v2:emissions:methane-geojson'))['X-Cache-Status'] == 'MISS'
        assert self.client.get(reverse('api:v2:emissions:methane-geojson'))['X-Cache-Status'] == 'HIT'
        carbonmapper.apply([row(name='near', lnglat=NEAR_BOTH), row(name='second', lnglat=(-119.0, 35.4))])
        response = self.client.get(reverse('api:v2:emissions:methane-geojson'))
        assert response['X-Cache-Status'] == 'MISS' and len(response.json()['features']) == 2

    def test_plumes_newest_first_with_bounds_and_image_url(self):
        with patch('camp.apps.emissions.importers.carbonmapper.fetch_plume_image', return_value=SAMPLE_PNG):
            carbonmapper.apply_plumes([
                plume_item(plume_id='older', lnglat=NEAR_BOTH, scene_timestamp='2026-01-01T00:00:00.000Z',
                           rate=100, unc=20, wind_speed=1.5, wind_dir=90, bounds=[-119.79, 36.73, -119.78, 36.74]),
                plume_item(plume_id='newer', lnglat=NEAR_BOTH, scene_timestamp='2026-06-01T00:00:00.000Z',
                           rate=200, unc=None, wind_speed=None, wind_dir=None),
            ])
        response = self.client.get(reverse('api:v2:emissions:methane-plumes', args=[self.source.sqid]))
        assert response.status_code == 200
        body = response.json()
        assert [p['id'] for p in body['plumes']] == [MethanePlume.objects.get(plume_id='newer').sqid, MethanePlume.objects.get(plume_id='older').sqid]
        older = body['plumes'][1]
        assert older['rate'] == 100.0 and older['uncertainty'] == 20.0 and older['rate_text'] == '100 ± 20 kg/h'
        assert older['wind_speed'] == 1.5 and older['wind_direction'] == 90.0
        assert older['bounds'] == [[-119.79, 36.74], [-119.78, 36.74], [-119.78, 36.73], [-119.79, 36.73]]
        assert older['image_url'] and older['image_url'].startswith('/')
        newer = body['plumes'][0]
        assert newer['uncertainty'] is None and newer['wind_speed'] is None and newer['rate_text'] == '200 kg/h'
        assert set(body) == {'source', 'plumes'}
        assert body['source'] == self.source.sqid

    def test_geojson_features_carry_their_newest_imaged_plume(self):
        # The overlay draws each source as its newest plume image.
        assert self.client.get(reverse('api:v2:emissions:methane-geojson')).json()['features'][0]['properties']['plume'] is None
        with patch('camp.apps.emissions.importers.carbonmapper.fetch_plume_image', return_value=SAMPLE_PNG):
            carbonmapper.apply_plumes([
                plume_item(plume_id='older', lnglat=NEAR_BOTH, scene_timestamp='2026-01-01T00:00:00.000Z', bounds=[-119.79, 36.73, -119.78, 36.74]),
                plume_item(plume_id='newer', lnglat=NEAR_BOTH, scene_timestamp='2026-06-01T00:00:00.000Z', bounds=[-119.8, 36.72, -119.77, 36.75]),
            ])
        methane.clear_caches()  # as an import does (apply() bumps the generation)
        plume = self.client.get(reverse('api:v2:emissions:methane-geojson')).json()['features'][0]['properties']['plume']
        assert plume['date'] == '2026-06-01'
        assert plume['bbox'] == [-119.8, 36.72, -119.77, 36.75]
        assert plume['image_url'] == MethanePlume.objects.get(plume_id='newer').image.url

    def test_plume_with_no_image_is_null(self):
        with patch('camp.apps.emissions.importers.carbonmapper.fetch_plume_image', return_value=None):
            carbonmapper.apply_plumes([plume_item(plume_id='noimg', lnglat=NEAR_BOTH)])
        body = self.client.get(reverse('api:v2:emissions:methane-plumes', args=[self.source.sqid])).json()
        assert body['plumes'][0]['image_url'] is None

    def test_unknown_source_is_404(self):
        response = self.client.get(reverse('api:v2:emissions:methane-plumes', args=['doesnotexist']))
        assert response.status_code == 404

    def test_source_with_no_plumes_is_empty(self):
        MethanePlume.objects.all().delete()
        body = self.client.get(reverse('api:v2:emissions:methane-plumes', args=[self.source.sqid])).json()
        assert body['plumes'] == []

    def test_plumes_cache_follows_the_methane_generation(self):
        # import_carbon_mapper always runs apply() (which bumps the
        # generation) before apply_plumes() in the same command invocation,
        # so a real import's new plumes are never served from a stale cache.
        url = reverse('api:v2:emissions:methane-plumes', args=[self.source.sqid])
        assert self.client.get(url)['X-Cache-Status'] == 'MISS'
        assert self.client.get(url)['X-Cache-Status'] == 'HIT'
        carbonmapper.apply([row(name='near', lnglat=NEAR_BOTH)])
        with patch('camp.apps.emissions.importers.carbonmapper.fetch_plume_image', return_value=SAMPLE_PNG):
            carbonmapper.apply_plumes([plume_item(plume_id='fresh', lnglat=NEAR_BOTH)])
        response = self.client.get(url)
        assert response['X-Cache-Status'] == 'MISS' and len(response.json()['plumes']) == 1



class MapAreaTests(TestCase):
    """Every map endpoint narrows to an area page's area (mapareas.get_shape), perhaps widened by ?buffer=1|3|5 miles."""
    fixtures = ['regions.yaml', 'emissions.yaml']

    def setUp(self):
        cache.clear()
        from camp.apps.emissions.tests.test_wells import make_well
        from camp.apps.emissions.tests.test_dairies import IN_KERN, NEAR_PLANT
        self.fresno = Region.objects.get(type=Region.Type.COUNTY, slug='fresno')
        self.kern = Region.objects.get(type=Region.Type.COUNTY, slug='kern')
        make_well('0401900004', NEAR_PLANT, self.fresno)
        make_well('0402900001', IN_KERN, self.kern)

    def test_wells_and_facilities_narrow_to_the_region(self):
        assert len(self.client.get(reverse('api:v2:emissions:wells-geojson')).json()['wells']) == 2
        assert len(self.client.get(reverse('api:v2:emissions:wells-geojson'), {'region': self.fresno.sqid}).json()['wells']) == 1
        names = {f['properties']['name'] for f in self.client.get(reverse('api:v2:emissions:geojson'), {'year': 2024, 'region': self.kern.sqid}).json()['features']}
        assert 'TEST PLANT' not in names
        assert self.client.get(reverse('api:v2:emissions:wells-geojson'), {'region': 'nope'}).status_code == 400

    def test_a_buffer_widens_the_shape(self):
        from camp.apps.emissions import areas
        exact = areas.map_shape(areas.RegionArea(self.fresno))
        wide = areas.map_shape(areas.RegionArea(self.fresno), 3)
        assert wide.area > exact.area and wide.contains(exact.point_on_surface)
        # A bad ?buffer= is an error, as the shared regions API's is.
        assert self.client.get(reverse('api:v2:emissions:wells-geojson'), {'region': self.fresno.sqid, 'buffer': '2'}).status_code == 400


class MethaneExplorerPinTests(TestCase):
    """
    The explorer's and dairy map's methane responses, byte for byte: work for
    other API clients must leave them alone.
    """
    fixtures = ['regions.yaml', 'emissions.yaml']

    def setUp(self):
        cache.clear()
        media_root = override_settings(MEDIA_ROOT=tempfile.mkdtemp())
        media_root.enable()
        self.addCleanup(media_root.disable)
        carbonmapper.apply([row(name='near', lnglat=NEAR_BOTH), row(name='bare', lnglat=(-119.0, 35.4), sector='1B2')])
        with patch('camp.apps.emissions.importers.carbonmapper.fetch_plume_image', return_value=SAMPLE_PNG):
            carbonmapper.apply_plumes([plume_item(
                plume_id='only', lnglat=NEAR_BOTH, scene_timestamp='2020-01-02T20:00:00.000Z', bounds=[-119.796, 36.726, -119.776, 36.746],
            )])
        self.near = MethaneSource.objects.get(source_name='near')
        self.bare = MethaneSource.objects.get(source_name='bare')
        self.plume = MethanePlume.objects.get()

    def body(self, name, *args, **params):
        response = self.client.get(reverse(f'api:v2:emissions:{name}', args=args), params)
        assert response.status_code == 200 and 'Cache-Control' not in response
        return b''.join(response.streaming_content).decode() if response.streaming else response.content.decode()

    def test_geojson(self):
        def feature(source, lnglat, group, sector, county, plume):
            return {
                'type': 'Feature', 'id': source.sqid, 'geometry': {'type': 'Point', 'coordinates': lnglat},
                'properties': {
                    'id': source.sqid, 'name': source.source_name, 'group': group, 'sector': sector,
                    'rate': 120.5, 'unc': 40.2, 'rate_text': '120 ± 40 kg/h', 'persistence': 0.4167, 'obs': 12, 'det': 5,
                    'county': county, 'plume': plume,
                },
            }
        expected = {
            'type': 'FeatureCollection',
            'properties': {'sources': 2, 'imported': methane.stamp().imported_at.date().isoformat()},
            'features': [
                feature(self.near, [-119.786, 36.736], 'livestock', 'Dairies & livestock', 'Fresno County', {
                    'image_url': f'/media/emissions/methane-plumes/2020/01/{self.plume.image.name.rsplit("/", 1)[1]}',
                    'bbox': [-119.796, 36.726, -119.776, 36.746], 'date': '2020-01-02',
                }),
                feature(self.bare, [-119.0, 35.4], 'oil-gas', 'Oil & gas', 'Kern County', None),
            ],
        }
        encode = api_settings.JSON_ENCODER().encode
        assert self.body('methane-geojson') == encode(expected)
        # The Methane tab's map: its sector filter ignores what it doesn't know.
        oil_gas = encode({**expected, 'features': expected['features'][1:]})
        assert self.body('methane-geojson', sector='oil-gas') == oil_gas
        assert self.body('methane-geojson', sector='oil-gas,nope') == oil_gas

    def test_plumes(self):
        assert self.body('methane-plumes', self.near.sqid) == api_settings.JSON_ENCODER().encode({
            'source': self.near.sqid,
            'plumes': [{
                'id': self.plume.sqid, 'observed_at': '2020-01-02T20:00:00+00:00', 'platform': 'Tanager', 'instrument': 'tan',
                'rate': 120.5, 'uncertainty': 40.2, 'rate_text': '120 ± 40 kg/h', 'wind_speed': 2.5, 'wind_direction': 38.6,
                'bounds': [[-119.796, 36.746], [-119.776, 36.746], [-119.776, 36.726], [-119.796, 36.726]],
                'image_url': self.plume.image.url,
            }],
        })


class MethaneRecentTests(TestCase):
    """/api/2.0/emissions/methane/recent/: the sources whose newest plume was flown inside the window, for clients on any origin."""
    fixtures = ['regions.yaml', 'emissions.yaml']

    # Noon Pacific: the window starts on 2025-12-23.
    NOW = datetime(2026, 12, 23, 20, tzinfo=dt_timezone.utc)

    def setUp(self):
        cache.clear()
        media_root = override_settings(MEDIA_ROOT=tempfile.mkdtemp())
        media_root.enable()
        self.addCleanup(media_root.disable)
        carbonmapper.apply([row(name='near', lnglat=NEAR_BOTH), row(name='kern', lnglat=(-119.0, 35.4), sector='1B2')])
        self.url = reverse('api:v2:emissions:methane-recent')

    def add(self, *items, image=SAMPLE_PNG):
        with patch('camp.apps.emissions.importers.carbonmapper.fetch_plume_image', return_value=image):
            carbonmapper.apply_plumes([plume_item(**item) for item in items])

    def get(self, now=None, headers=None, **params):
        with patch('django.utils.timezone.now', return_value=now or self.NOW):
            return self.client.get(self.url, params, headers=headers)

    def names(self, **kwargs):
        return [feature['properties']['name'] for feature in self.get(**kwargs).json()['features']]

    def test_the_windows_edge_and_the_day_it_passes(self):
        # 23:30 Pacific on the day before the window starts, then 00:30 on its first day.
        self.add(
            dict(plume_id='out', lnglat=NEAR_BOTH, scene_timestamp='2025-12-23T07:30:00.000Z'),
            dict(plume_id='in', lnglat=(-119.0, 35.4), scene_timestamp='2025-12-23T08:30:00.000Z'),
        )
        assert self.names() == ['kern']
        # The next Pacific day, with no import in between: aged out, not served from the cache.
        assert self.names(now=self.NOW + timedelta(days=1)) == []

    def test_the_window_starts_on_a_real_date(self):
        for today, months, start in (
            ((2026, 12, 23), 12, '2025-12-23'), ((2028, 2, 29), 12, '2027-02-28'),
            ((2026, 3, 31), 1, '2026-02-28'), ((2026, 1, 15), 1, '2025-12-15'),
        ):
            now = datetime(*today, 20, tzinfo=dt_timezone.utc)
            with patch('django.utils.timezone.now', return_value=now), override_settings(METHANE_RECENT_MONTHS=months):
                assert methane.recent_cutoff().date().isoformat() == start

    def test_the_window_is_a_setting(self):
        self.add(dict(plume_id='old', scene_timestamp='2025-08-01T20:00:00.000Z'))
        assert self.names() == []
        with override_settings(METHANE_RECENT_MONTHS=18):
            assert self.names() == ['near']

    def test_feature_carries_the_newest_plume_and_its_own_rate(self):
        self.add(
            dict(plume_id='older', scene_timestamp='2026-03-01T20:00:00.000Z', rate=900, unc=90),
            dict(plume_id='newer', scene_timestamp='2026-08-04T20:00:00.000Z', rate=60, unc=None, bounds=[-119.8, 36.72, -119.77, 36.75]),
        )
        body = self.get().json()
        assert set(body) == {'type', 'properties', 'features'} and body['properties']['sources'] == 1
        assert body['properties']['imported'] is not None
        # Everything but the plume is what geojson/ sends: the rate is the source's.
        explorer = next(f for f in methane.collection()['features'] if f['properties']['name'] == 'near')
        feature = body['features'][0]
        plume = feature['properties'].pop('plume')
        assert feature == {**explorer, 'properties': {k: v for k, v in explorer['properties'].items() if k != 'plume'}}
        assert feature['properties']['rate_text'] == '120 ± 40 kg/h'
        assert plume == {
            'image_url': 'http://testserver' + MethanePlume.objects.get(plume_id='newer').image.url,
            'bbox': [-119.8, 36.72, -119.77, 36.75], 'date': '2026-08-04',
            'rate': 60.0, 'unc': None, 'rate_text': '60 kg/h',
        }

    def test_a_newest_plume_without_an_image_keeps_the_source(self):
        self.add(dict(plume_id='pictured', scene_timestamp='2026-01-05T20:00:00.000Z'))
        self.add(
            dict(plume_id='pictured', scene_timestamp='2026-01-05T20:00:00.000Z'),
            dict(plume_id='bare', scene_timestamp='2026-08-04T20:00:00.000Z'), image=None,
        )
        plume = self.get().json()['features'][0]['properties']['plume']
        assert plume['image_url'] is None and plume['date'] == '2026-08-04'

    @override_settings(ALLOWED_HOSTS=['*'])
    def test_image_urls_are_absolute_per_host(self):
        self.add(dict(plume_id='only', scene_timestamp='2026-08-04T20:00:00.000Z'))
        name = MethanePlume.objects.get().image.url
        for host in ('localhost', 'other.ngrok.io', 'localhost'):
            plume = self.get(headers={'host': host}).json()['features'][0]['properties']['plume']
            assert plume['image_url'] == f'http://{host}{name}'

    def test_a_stored_absolute_url_is_left_alone(self):
        # Production's storage already returns S3's absolute URL.
        self.add(dict(plume_id='only', scene_timestamp='2026-08-04T20:00:00.000Z'))
        s3 = 'https://bucket.s3.amazonaws.com/files/emissions/a%20b.png'
        with patch('django.core.files.storage.FileSystemStorage.url', return_value=s3):
            assert self.get().json()['features'][0]['properties']['plume']['image_url'] == s3

    def test_filters(self):
        self.add(
            dict(plume_id='a', lnglat=NEAR_BOTH, scene_timestamp='2026-08-04T20:00:00.000Z'),
            dict(plume_id='b', lnglat=(-119.0, 35.4), scene_timestamp='2026-08-04T20:00:00.000Z'),
        )
        kern = Region.objects.get(type=Region.Type.COUNTY, slug='kern')
        assert self.names() == ['near', 'kern']
        assert self.names(sector='oil-gas') == ['kern']
        assert self.names(sector='oil-gas,livestock') == ['near', 'kern']
        assert self.names(sector=['livestock', 'oil-gas']) == ['near', 'kern']
        assert self.names(sector='') == ['near', 'kern']
        assert self.names(region=kern.sqid) == ['kern']
        assert self.names(lat=36.736, lng=-119.786, radius=1) == ['near']
        assert self.get(sector='oil-gas').json()['properties']['sources'] == 1

    def test_bad_filters_are_400s(self):
        for params in ({'sector': 'oil-gas,nope'}, {'sector': ['nope', 'oil-gas']}, {'region': 'nope'}, {'lat': 'x', 'lng': '1'}):
            response = self.get(**params)
            assert response.status_code == 400 and response.json()['error'] and response['Cache-Control'] == 'no-cache', params

    def test_404_before_any_import(self):
        SourceImport.objects.filter(source='carbon-mapper').delete()
        methane.clear_caches()
        assert self.get().status_code == 404

    def test_caching_follows_imports(self):
        self.add(dict(plume_id='a', scene_timestamp='2026-08-04T20:00:00.000Z'))
        first = self.get()
        assert first['Cache-Control'] == 'public, max-age=3600' and first['X-Cache-Status'] == 'MISS'
        hit = self.get()
        assert hit['X-Cache-Status'] == 'HIT' and hit.content == first.content and hit['Cache-Control'] == 'public, max-age=3600'
        self.add(
            dict(plume_id='a', scene_timestamp='2026-08-04T20:00:00.000Z'),
            dict(plume_id='b', lnglat=(-119.0, 35.4), scene_timestamp='2026-08-04T20:00:00.000Z'),
        )
        assert self.names() == ['near', 'kern']


class EmissionsMetaTests(TestCase):
    fixtures = ['regions.yaml', 'emissions.yaml']

    def setUp(self):
        cache.clear()

    def meta(self):
        response = self.client.get(reverse('api:v2:emissions:meta'))
        assert response.status_code == 200 and response['Cache-Control'] == 'public, max-age=3600'
        return response.json()['data']['methane']

    def test_shape(self):
        assert self.meta() == {
            'groups': [
                {'key': 'oil-gas', 'label': 'Oil & gas', 'color': '#0f766e', 'order': 1},
                {'key': 'livestock', 'label': 'Dairies & livestock', 'color': '#7c3aed', 'order': 2},
                {'key': 'waste', 'label': 'Waste, water & recycling', 'color': '#b45309', 'order': 3},
                {'key': 'other', 'label': 'Other', 'color': '#6b7280', 'order': 4},
            ],
            'attribution': {
                'text': 'Data by Carbon Mapper®', 'url': 'https://carbonmapper.org',
                'license': 'Carbon Mapper non-commercial terms, https://carbonmapper.org/terms',
                'license_url': 'https://carbonmapper.org/terms',
            },
            'recent': {'months': 12, 'label': 'Plumes seen in the last 12 months'},
            'links': {
                'source_area': 'http://testserver/tools/emissions/near/methane/?radius=1',
                'methane_page': 'http://testserver/tools/emissions/methane/',
            },
            'link_params': {
                'source_area': [{'param': 'lat', 'from': 'lat'}, {'param': 'lng', 'from': 'lng'}],
                'methane_page': [{'param': 'sector', 'from': 'group'}],
            },
        }

    def test_every_group_is_listed(self):
        assert {group['key'] for group in self.meta()['groups']} == set(MethaneSource.Group.values)

    def test_the_window_label_follows_the_setting(self):
        with override_settings(METHANE_RECENT_MONTHS=1):
            assert self.meta()['recent'] == {'months': 1, 'label': 'Plumes seen in the last month'}

    def test_filled_links_open_pages_with_the_source(self):
        carbonmapper.apply([row(name='near', lnglat=NEAR_BOTH), row(name='kern', lnglat=(-119.0, 35.4), sector='1B2')])
        meta = self.meta()
        feature = self.client.get(reverse('api:v2:emissions:methane-geojson')).json()['features'][0]
        lng, lat = feature['geometry']['coordinates']
        values = {'lat': lat, 'lng': lng, 'group': feature['properties']['group']}
        for key in ('source_area', 'methane_page'):
            url = meta['links'][key]
            for entry in meta['link_params'][key]:
                url += ('&' if '?' in url else '?') + urlencode({entry['param']: values[entry['from']]})
            response = self.client.get(url)
            assert response.status_code == 200, url
            assert '<p class="heading">Methane sources</p><p class="title">1</p>' in response.content.decode(), url
