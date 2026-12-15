from django.test import Client, TestCase
from django.urls import reverse

from camp.apps.entries import models as E

EXPECTED = {
    'temperature': [
        ('freezing', 'Freezing', None, 32, '#4c6edb'),
        ('cold', 'Cold', 32, 50, '#6fa8dc'),
        ('cool', 'Cool', 50, 65, '#8fd3c7'),
        ('mild', 'Mild', 65, 80, '#a6d96a'),
        ('warm', 'Warm', 80, 90, '#fee08b'),
        ('hot', 'Hot', 90, 100, '#fdae61'),
        ('very-hot', 'Very hot', 100, 110, '#f46d43'),
        ('extreme-heat', 'Extreme heat', 110, None, '#a50026'),
    ],
    'humidity': [
        ('very-dry', 'Very dry', 0, 20, '#a6611a'),
        ('dry', 'Dry', 20, 40, '#dfc27d'),
        ('comfortable', 'Comfortable', 40, 60, '#cfe3d4'),
        ('humid', 'Humid', 60, 80, '#80cdc1'),
        ('very-humid', 'Very humid', 80, None, '#016c5f'),
    ],
    'dewpoint': [
        ('very-dry', 'Very dry', None, 40, '#dfc27d'),
        ('comfortable', 'Comfortable', 40, 55, '#80cdc1'),
        ('sticky', 'Sticky', 55, 65, '#35978f'),
        ('oppressive', 'Oppressive', 65, None, '#01665e'),
    ],
    'windspeed': [
        ('calm', 'Calm', 0, 1, '#d9d9d9'),
        ('light-air', 'Light air', 1, 4, '#cbc9e2'),
        ('light-breeze', 'Light breeze', 4, 8, '#bcbddc'),
        ('gentle-breeze', 'Gentle breeze', 8, 13, '#9e9ac8'),
        ('moderate-breeze', 'Moderate breeze', 13, 19, '#807dba'),
        ('fresh-breeze', 'Fresh breeze', 19, 25, '#6a51a3'),
        ('strong', 'Strong', 25, 39, '#54278f'),
        ('gale', 'Gale', 39, None, '#3f007d'),
    ],
    'precipitation': [
        ('none', 'None', 0, 0.01, '#d9d9d9'),
        ('light', 'Light', 0.01, 0.10, '#c6dbef'),
        ('moderate', 'Moderate', 0.10, 0.50, '#6baed6'),
        ('heavy', 'Heavy', 0.50, 1.00, '#2171b5'),
        ('very-heavy', 'Very heavy', 1.00, None, '#08306b'),
    ],
}

SITING_TEXT = (
    'Measured 2 m above irrigated grass at agricultural weather stations, '
    'so readings can run cooler and more humid than nearby streets.'
)

ENTRY_MODELS = [E.Temperature, E.Humidity, E.DewPoint, E.WindSpeed, E.Precipitation]


class WeatherMetaTests(TestCase):
    url = '/api/2.0/monitors/weather/meta/'

    def get(self):
        return Client().get(reverse('api:v2:monitors:weather-meta'))

    def data(self):
        return self.get().json()['data']

    def test_url_and_cache_control(self):
        assert reverse('api:v2:monitors:weather-meta') == self.url
        response = self.get()
        assert response.status_code == 200
        assert response['Cache-Control'] == 'public, max-age=3600'

    def test_scale_tables(self):
        scales = self.data()['scales']
        for scale_id, expected in EXPECTED.items():
            levels = scales[scale_id]['levels']
            got = [(l['key'], l['label'], l['min'], l['max'], l['color']) for l in levels]
            assert got == expected, scale_id

    def test_levels_contiguous_and_unique(self):
        for scale_id, scale in self.data()['scales'].items():
            levels = scale['levels']
            keys = [l['key'] for l in levels]
            assert len(keys) == len(set(keys)), scale_id
            for a, b in zip(levels, levels[1:]):
                assert a['max'] == b['min'], scale_id

    def test_units_and_labels_from_entries(self):
        scales = self.data()['scales']
        assert set(scales) == {'temperature', 'humidity', 'dewpoint', 'windspeed', 'precipitation'}
        for model in ENTRY_MODELS:
            scale = scales[model.entry_type]
            assert scale['units'] == model.units
            assert scale['label'] == str(model.label)

    def test_level_shape(self):
        scales = self.data()['scales']
        for scale_id, scale in scales.items():
            assert scale['kind'] == 'range'
            for field in ('averaging_hours', 'daily_statistic', 'daily_statistic_label',
                          'period_statistic', 'period_statistic_label'):
                assert scale[field] is None, (scale_id, field)
            for level in scale['levels']:
                assert level['tier'] is None
                assert level['guidance'] == ''
                assert level['description']
        assert scales['dewpoint']['source']['url'].startswith('https://www.weather.gov/')
        assert scales['windspeed']['source']['url'].startswith('https://www.weather.gov/')
        for scale_id in ('temperature', 'humidity', 'precipitation'):
            assert scales[scale_id]['source'] is None

    def test_siting_note(self):
        assert self.data()['notes'] == {
            'siting': {
                'key': 'siting',
                'text': SITING_TEXT,
                'applies_to': ['temperature', 'humidity', 'dewpoint'],
            }
        }

    def test_monitor_meta_unchanged(self):
        response = Client().get(reverse('api:v2:monitors:monitor-meta'))
        entries = response.json()['data']['entries']
        for entry_type in ('temperature', 'humidity', 'dewpoint', 'windspeed', 'precipitation'):
            assert entries[entry_type]['scale'] is None
