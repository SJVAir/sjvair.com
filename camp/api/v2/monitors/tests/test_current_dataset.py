from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.contrib.gis.geos import Point
from django.core.cache import cache
from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from camp.api.v2.monitors import endpoints
from camp.apps.calibrations.models import DefaultCalibration
from camp.apps.entries import models as entry_models
from camp.apps.monitors.cimis.models import CIMIS
from camp.apps.monitors.purpleair.models import PurpleAir
from camp.utils.test import get_response_data

from camp.api.v2.monitors.tests.test_current_pin import body, factory, fetch

current_data = endpoints.CurrentData.as_view()
POINT = Point(-119.7871, 36.7378, srid=4326)


def ids(content):
    return [row['id'] for row in content['data']]


class CurrentDatasetTests(TestCase):
    fixtures = ['purple-air.yaml', 'default-calibrations.yaml']

    def setUp(self):
        cache.clear()
        now = timezone.now()
        self.temperature = Decimal('75.5')

        self.a = self.cimis('CIMIS A', '1')
        self.a.create_entry(entry_models.Temperature, timestamp=now, value=self.temperature)
        # Older than CIMIS' LAST_ACTIVE_LIMIT (4 h), inside the active window.
        self.a.create_entry(entry_models.Humidity, timestamp=now - timedelta(hours=5),
            value=Decimal('40.0'))

        self.hidden = self.cimis('CIMIS Hidden', '2', is_hidden=True)
        self.hidden.create_entry(entry_models.Temperature, timestamp=now, value=Decimal('70.0'))

        self.stale = self.cimis('CIMIS Stale', '3')
        self.stale.create_entry(
            entry_models.Temperature,
            timestamp=now - timedelta(days=settings.MONITOR_ACTIVE_WINDOW_DAYS + 1),
            value=Decimal('70.0'),
        )

    def tearDown(self):
        cache.clear()

    def cimis(self, name, station_number, **kwargs):
        kwargs.setdefault('position', POINT)
        return CIMIS.objects.create(
            name=name,
            station_number=station_number,
            location=CIMIS.LOCATION.outside,
            **kwargs,
        )

    def cache_key(self, entry_type, params=None):
        kwargs = {'entry_type': entry_type}
        view = endpoints.CurrentData()
        view.request = factory.get(reverse('api:v2:monitors:current-data', kwargs=kwargs), params or {})
        view.kwargs = kwargs
        return view.get_view_cache_key()

    def weather(self, entry_type='temperature', **params):
        response = fetch(current_data, entry_type, {'dataset': 'weather', **params})
        return response, get_response_data(response)

    def test_weather_lists_active_visible_cimis(self):
        response, content = self.weather()
        assert response.status_code == 200
        assert ids(content) == [str(self.a.pk)]
        assert content['data'][0]['type'] == 'cimis'

    def test_latest_is_raw_reading(self):
        _, content = self.weather()
        latest = content['data'][0]['latest']
        # Temperature serializes its value as temperature_f/temperature_c (serialized_data()).
        assert Decimal(str(latest['temperature_f'])) == self.temperature
        assert latest['stage'] == entry_models.Temperature.Stage.RAW
        assert not DefaultCalibration.objects.filter(monitor_type='cimis').exists()

    def test_is_active_per_entry_type(self):
        _, content = self.weather('temperature')
        assert content['data'][0]['is_active'] is True

        _, content = self.weather('humidity')
        assert ids(content) == [str(self.a.pk)]
        assert content['data'][0]['is_active'] is False

    def test_entry_type_not_in_dataset_is_empty(self):
        for entry_type in ('pm25', 'o3'):
            with self.subTest(entry_type=entry_type):
                response, content = self.weather(entry_type)
                assert response.status_code == 200
                assert content['data'] == []

    def test_unknown_dataset_400_not_cached(self):
        for value in ('bogus', ''):
            with self.subTest(value=value):
                for attempt in range(2):
                    response = fetch(current_data, 'pm25', {'dataset': value})
                    assert response.status_code == 400
                    assert get_response_data(response) == {'error': f'Unknown dataset: {value}.'}
                    assert response['Cache-Control'] == 'no-cache'
                    if attempt:
                        assert not response.has_header('X-Cache-Status')

    def test_near_miss_datasets_400(self):
        for value in ('Weather', ' '):
            with self.subTest(value=value):
                assert fetch(current_data, 'temperature', {'dataset': value}).status_code == 400

    def test_air_quality_matches_default_and_shares_entry(self):
        for entry_type in ('pm25', 'o3'):
            with self.subTest(entry_type=entry_type):
                cache.clear()
                bare = fetch(current_data, entry_type)
                assert bare['X-Cache-Status'] == 'MISS'
                expected = body(bare)
                response = fetch(current_data, entry_type, {'dataset': 'air-quality'})
                assert response['X-Cache-Status'] == 'HIT'
                assert body(response) == expected
                assert self.cache_key(entry_type, {'dataset': 'air-quality'}) == self.cache_key(entry_type)

    def test_weather_cached_separately(self):
        bare = fetch(current_data, 'temperature')
        assert str(self.a.pk) not in ids(get_response_data(bare))

        response = fetch(current_data, 'temperature', {'dataset': 'weather'})
        assert response['X-Cache-Status'] == 'MISS'
        assert ids(get_response_data(response)) == [str(self.a.pk)]

        again = fetch(current_data, 'temperature')
        assert again['X-Cache-Status'] == 'HIT'
        assert str(self.a.pk) not in ids(get_response_data(again))

        assert self.cache_key('temperature', {'dataset': 'weather'}) != self.cache_key('temperature')

    @override_settings(MONITOR_OPT_IN_TYPES={'not-a-type': 'weather'})
    def test_opt_in_without_type_lists_none(self):
        response, content = self.weather()
        assert response.status_code == 200
        assert content['data'] == []

    def test_repeated_dataset_uses_last_value(self):
        default = body(fetch(current_data, 'temperature', {'_cc': 1}))
        params = [('dataset', 'weather'), ('dataset', 'air-quality')]
        response = fetch(current_data, 'temperature', params + [('_cc', '1')])
        assert response.status_code == 200
        assert body(response) == default
        assert self.cache_key('temperature', params) == self.cache_key('temperature')

        params = [('dataset', 'air-quality'), ('dataset', 'weather')]
        response = fetch(current_data, 'temperature', params + [('_cc', '1')])
        assert response.status_code == 200
        assert ids(get_response_data(response)) == [str(self.a.pk)]
        assert self.cache_key('temperature', params) != self.cache_key('temperature')

    def count_weather_queries(self):
        with CaptureQueriesContext(connection) as ctx:
            response = fetch(current_data, 'temperature', {'dataset': 'weather', '_cc': 1})
            content = get_response_data(response)
        return len(ctx), content

    def test_weather_query_count_flat(self):
        one, content = self.count_weather_queries()
        assert len(content['data']) == 1

        now = timezone.now()
        for i in range(5):
            station = self.cimis(f'CIMIS Extra {i}', str(100 + i))
            station.create_entry(entry_models.Temperature, timestamp=now, value=Decimal('70.0'))

        six, content = self.count_weather_queries()
        assert len(content['data']) == 6
        assert one == six

    def test_weather_only_positioned_cimis(self):
        now = timezone.now()
        purpleair = PurpleAir.objects.get(sensor_id=8892)
        purpleair.create_entry(entry_models.Temperature, timestamp=now, value=Decimal('70.0'))
        unpositioned = self.cimis('CIMIS Nowhere', '4', position=None)
        unpositioned.create_entry(entry_models.Temperature, timestamp=now, value=Decimal('70.0'))

        _, content = self.weather()
        assert str(purpleair.pk) not in ids(content)
        assert str(unpositioned.pk) not in ids(content)
        assert ids(content) == [str(self.a.pk)]

    def test_device_filter_applies(self):
        response, content = self.weather(device='PurpleAir')
        assert response.status_code == 200
        assert content['data'] == []
