import json

from django.contrib.gis.geos import GEOSGeometry
from django.test import TestCase, RequestFactory
from django.urls import reverse

from camp.api.v2.hpi import endpoints
from camp.apps.hpi.fields import HPI_FIELDS
from camp.apps.hpi.models import HPI3
from camp.apps.regions.models import Boundary, Region
from camp.utils.test import get_response_data

hpi3_list = endpoints.HPI3List.as_view()
hpi3_detail = endpoints.HPI3Detail.as_view()


class HPI3EndpointTests(TestCase):
    fixtures = ['hpi']

    def setUp(self):
        self.factory = RequestFactory()

    def tracts(self, params):
        response = hpi3_list(self.factory.get('/', params))
        assert response.status_code == 200
        return sorted(r['tract'] for r in get_response_data(response)['data'])

    def test_list_2020_returns_two_records(self):
        response = hpi3_list(self.factory.get('/', {'year': '2020'}))
        assert response.status_code == 200
        assert len(get_response_data(response)['data']) == 2

    def test_list_2010_returns_one_record(self):
        response = hpi3_list(self.factory.get('/', {'year': '2010'}))
        assert response.status_code == 200
        assert len(get_response_data(response)['data']) == 1

    def test_list_defaults_to_2020_when_year_omitted(self):
        data = get_response_data(hpi3_list(self.factory.get('/')))
        assert len(data['data']) == 2
        assert all(r['census_year'] == '2020' for r in data['data'])

    def test_list_census_year_matches_requested_year(self):
        data = get_response_data(hpi3_list(self.factory.get('/', {'year': '2010'})))
        assert all(r['census_year'] == '2010' for r in data['data'])

    def test_list_records_have_expected_fields(self):
        data = get_response_data(hpi3_list(self.factory.get('/')))
        record = data['data'][0]
        for key in (
            'id', 'tract', 'census_year', 'hpi', 'hpi_p', 'hpi_quartile',
            'least_healthy_25pct', 'economic_p', 'water_contam', 'pop_latino_pct',
            'source_version',
        ):
            assert key in record

    def test_list_rows_carry_name(self):
        data = get_response_data(hpi3_list(self.factory.get('/')))['data']
        names = {r['tract']: r['name'] for r in data}
        assert names == {
            '06019000201': 'Census Tract 2.01, Fresno County',
            '06019000202': 'Census Tract Census Tract 2.02',
        }

    def test_detail_carries_name(self):
        data = get_response_data(hpi3_detail(self.factory.get('/'), tract='06019000201'))
        assert data['data']['name'] == 'Census Tract 2.01, Fresno County'

    def test_list_query_count_does_not_grow_with_rows(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        with CaptureQueriesContext(connection) as two:
            assert len(get_response_data(hpi3_list(self.factory.get('/')))['data']) == 2
        HPI3.objects.filter(pk=2).delete()
        with CaptureQueriesContext(connection) as one:
            assert len(get_response_data(hpi3_list(self.factory.get('/')))['data']) == 1
        assert len(two) == len(one)

    def test_detail_returns_correct_tract(self):
        response = hpi3_detail(self.factory.get('/'), tract='06019000201')
        data = get_response_data(response)
        assert response.status_code == 200
        assert data['data']['tract'] == '06019000201'
        assert data['data']['census_year'] == '2020'

    def test_detail_404_for_unknown_tract(self):
        response = hpi3_detail(self.factory.get('/'), tract='99999999999')
        assert response.status_code == 404

    def test_detail_404_for_tract_on_other_vintage(self):
        # Tract 202 has no 2010 row; it must not fall back to the 2020 one.
        response = hpi3_detail(self.factory.get('/', {'year': '2010'}), tract='06019000202')
        assert response.status_code == 404

    def test_filter_least_healthy(self):
        assert self.tracts({'least_healthy_25pct': 'true'}) == ['06019000202']

    def test_filter_hpi_p_gte(self):
        assert self.tracts({'hpi_p__gte': '0.5'}) == ['06019000201']

    def test_filter_hpi_quartile(self):
        assert self.tracts({'hpi_quartile': '3'}) == ['06019000201']

    def test_filter_pm25_p_lt(self):
        assert self.tracts({'pm25_p__lt': '0.08'}) == ['06019000202']


class HPI3RegionFilterTests(TestCase):
    # Fixture tracts (2020 boundaries):
    #   Tract 2.01: lon -119.8 to -119.7, lat 36.7 to 36.8
    #   Tract 2.02: lon -119.7 to -119.6, lat 36.7 to 36.8
    fixtures = ['hpi']

    COVERS_BOTH = 'MULTIPOLYGON (((-119.9 36.6, -119.5 36.6, -119.5 36.9, -119.9 36.9, -119.9 36.6)))'
    COVERS_ONLY_2_01 = 'MULTIPOLYGON (((-119.9 36.6, -119.71 36.6, -119.71 36.9, -119.9 36.9, -119.9 36.6)))'
    COVERS_NEITHER = 'MULTIPOLYGON (((-120.5 38.0, -120.4 38.0, -120.4 38.1, -120.5 38.1, -120.5 38.0)))'
    EXACT_2_01 = 'MULTIPOLYGON (((-119.8 36.7, -119.7 36.7, -119.7 36.8, -119.8 36.8, -119.8 36.7)))'

    url = 'api:v2:hpi:hpi3-list'

    def _create_region(self, geometry_wkt=None):
        region = Region.objects.create(
            name='Test City', slug='test-city', type=Region.Type.CITY, external_id='9999',
        )
        if geometry_wkt:
            boundary = Boundary.objects.create(
                region=region, version='2020',
                geometry=GEOSGeometry(geometry_wkt, srid=4326),
            )
            region.boundary = boundary
            region.save()
        return region

    def get(self, **params):
        return self.client.get(reverse(self.url), {'year': '2020', **params})

    def test_region_covering_both_tracts_returns_two(self):
        region = self._create_region(self.COVERS_BOTH)
        assert self.get(region_id=region.sqid).json()['count'] == 2

    def test_region_covering_one_tract_returns_one(self):
        region = self._create_region(self.COVERS_ONLY_2_01)
        data = self.get(region_id=region.sqid).json()
        assert data['count'] == 1
        assert data['data'][0]['tract'] == '06019000201'

    def test_region_outside_tracts_returns_empty(self):
        region = self._create_region(self.COVERS_NEITHER)
        assert self.get(region_id=region.sqid).json()['count'] == 0

    def test_region_without_boundary_returns_empty(self):
        region = self._create_region()
        assert self.get(region_id=region.sqid).json()['count'] == 0

    def test_invalid_region_id_returns_empty(self):
        assert self.get(region_id='BOGUS').json()['count'] == 0

    def test_within_mode_contained_excludes_touching_tract(self):
        region = self._create_region(self.EXACT_2_01)
        data = self.get(region_id=region.sqid, within_mode='contained').json()
        assert [r['tract'] for r in data['data']] == ['06019000201']

    def test_unknown_within_mode_is_400(self):
        region = self._create_region(self.EXACT_2_01)
        response = self.get(region_id=region.sqid, within_mode='bogus')
        assert response.status_code == 400
        assert response.json() == {'error': 'within_mode must be contained or overlaps.'}


class HPI3MetaTests(TestCase):
    fixtures = ['hpi']

    def test_meta_column_is_a_key_of_the_tract_record(self):
        # A client reads a field's value from a list or detail tract record at `column`,
        # and its percentile at `<column>_p` when `percentile` is true.
        fields = self.client.get(reverse('api:v2:hpi:hpi3-meta')).json()['data']['fields']
        response = hpi3_detail(RequestFactory().get('/'), tract='06019000201')
        record = get_response_data(response)['data']
        for f in HPI_FIELDS:
            meta = fields[f.id]
            assert meta['column'] == f.model_field, f.id
            assert meta['column'] in record, f.id
            if meta['percentile']:
                assert f"{meta['column']}_p" in record, f.id
            else:
                assert f"{meta['column']}_p" not in record, f.id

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
        assert list(data['texts']['quartile']) == ['1', '2', '3', '4']

    def test_meta_has_short_no_score_label(self):
        data = self.client.get(reverse('api:v2:hpi:hpi3-meta')).json()['data']
        assert data['texts']['no_score_label'] == 'No HPI score'

    def test_meta_has_field_percentile_text(self):
        # Single fields use `field_percentile`; the overall score keeps `percentile`.
        texts = self.client.get(reverse('api:v2:hpi:hpi3-meta')).json()['data']['texts']
        assert texts['field_percentile'] == 'Better than {percent} of California census tracts'
        assert texts['percentile'] == 'Healthier conditions than {percent} of California census tracts'

    def test_meta_has_outline_scale_outside_scales(self):
        data = self.client.get(reverse('api:v2:hpi:hpi3-meta')).json()['data']
        assert 'outline' not in data['scales']
        outline = data['outline']
        assert outline['id'] == 'hpi-outline'
        assert outline['label'] == 'Least healthy 25% of California tracts'
        assert len(outline['levels']) == 1
        level = outline['levels'][0]
        assert level['key'] == 'least-healthy'
        assert level['label'] == outline['label']
        assert level['color'] == '#dd3497'
        assert level['value'] == 1
        assert level['opacity'] == 0

    def test_meta_is_plain_json(self):
        response = endpoints.HPI3Meta.as_view()(RequestFactory().get('/'))
        payload = get_response_data(response)
        json.dumps(payload)  # no lazy objects
        assert isinstance(payload['data']['fields']['hpi-score']['summary'], str)
        assert response['Cache-Control'] == 'public, max-age=3600'


class HPI3ValuesTests(TestCase):
    fixtures = ['hpi']

    def get(self, **params):
        return self.client.get(reverse('api:v2:hpi:hpi3-values'), params)

    def test_route_is_not_a_tract(self):
        assert reverse('api:v2:hpi:hpi3-values').endswith('/hpi/3.0/values/')
        assert self.get(field='hpi-score').status_code == 200

    def test_overall_field_carries_quartile_and_least_healthy(self):
        HPI3.objects.filter(pk=1).update(hpi_p=0.7)
        response = self.get(field='hpi-score')
        assert response['Cache-Control'] == 'public, max-age=3600'
        data = response.json()['data']
        assert data['field'] == 'hpi-score'
        assert list(data['tracts']) == ['06019000201', '06019000202']
        assert data['tracts']['06019000201'] == {
            'name': 'Census Tract 2.01, Fresno County', 'value': 0.5, 'percentile': 0.7,
            'scored': True, 'quartile': 3, 'least_healthy': False,
        }

    def test_unscored_tract_has_scored_false_and_nulls(self):
        HPI3.objects.filter(pk=2).update(hpi=None, hpi_p=None, hpi_quartile=None, least_healthy_25pct=None)
        tract = self.get(field='hpi-score').json()['data']['tracts']['06019000202']
        assert tract == {
            'name': 'Census Tract Census Tract 2.02', 'value': None, 'percentile': None,
            'scored': False, 'quartile': None, 'least_healthy': None,
        }

    def test_scored_follows_the_overall_score_not_the_field(self):
        HPI3.objects.filter(pk=2).update(hpi=None)
        tract = self.get(field='hpi-pm25').json()['data']['tracts']['06019000202']
        assert tract['value'] == 14.9
        assert tract['percentile'] == 0.05
        assert tract['scored'] is False
        assert 'quartile' not in tract

    def test_context_field_has_no_percentile_or_quartile(self):
        HPI3.objects.filter(pk=1).update(pop_white_pct=0.4)
        tracts = self.get(field='hpi-white').json()['data']['tracts']
        assert tracts['06019000201']['value'] == 0.4
        for tract in tracts.values():
            assert tract['percentile'] is None
            assert 'quartile' not in tract and 'least_healthy' not in tract

    def test_only_2020_rows(self):
        # The fixture's 2010 row has no 2020 twin: two tracts, not three.
        assert len(self.get(field='hpi-score').json()['data']['tracts']) == 2

    def test_bad_field_is_400_naming_field(self):
        for params in ({'field': 'pm25'}, {'field': 'hpi'}, {'field': ''}, {}):
            response = self.get(**params)
            assert response.status_code == 400, params
            assert 'field' in response.json()['error']

    def test_query_count_does_not_grow_with_rows(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        with CaptureQueriesContext(connection) as two:
            assert len(self.get(field='hpi-score').json()['data']['tracts']) == 2
        HPI3.objects.filter(pk=2).delete()
        with CaptureQueriesContext(connection) as one:
            assert len(self.get(field='hpi-score').json()['data']['tracts']) == 1
        assert len(two) == len(one)
