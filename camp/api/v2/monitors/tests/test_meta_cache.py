from django.core.cache import cache
from django.test import Client, TestCase, override_settings
from django.urls import reverse

URL = reverse('api:v2:monitors:monitor-meta')


@override_settings(ALLOWED_HOSTS=['*'])
class MonitorMetaQueryTests(TestCase):
    fixtures = ['default-calibrations.yaml']

    def setUp(self):
        cache.clear()

    def test_meta_miss_runs_one_query(self):
        with self.assertNumQueries(1):
            response = Client().get(URL)
        assert response.status_code == 200
