from django.core.cache import cache
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from camp.apps.calibrations.models import DefaultCalibration
from camp.utils.test import get_response_data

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


def body(response):
    if getattr(response, 'streaming', False):
        return b''.join(response.streaming_content)
    return response.content


@override_settings(ALLOWED_HOSTS=['*'])
class MonitorMetaCacheTests(TestCase):
    fixtures = ['default-calibrations.yaml']

    def setUp(self):
        cache.clear()

    def test_hit_runs_no_queries(self):
        miss = Client().get(URL)
        assert miss['X-Cache-Status'] == 'MISS'
        with self.assertNumQueries(0):
            hit = Client().get(URL)
        assert hit['X-Cache-Status'] == 'HIT'
        assert body(hit) == body(miss)

    def test_cache_control_on_miss_and_hit(self):
        miss = Client().get(URL)
        hit = Client().get(URL)
        assert miss['X-Cache-Status'] == 'MISS'
        assert hit['X-Cache-Status'] == 'HIT'
        assert miss['Cache-Control'] == 'public, max-age=3600'
        assert hit['Cache-Control'] == 'public, max-age=3600'

    def test_query_string_shares_entry(self):
        first = Client().get(URL)
        other = Client().get(URL, {'foo': '1'})
        assert other['X-Cache-Status'] == 'HIT'
        assert body(other) == body(first)

    def test_hosts_get_their_own_url(self):
        www = Client().get(URL, HTTP_HOST='www.sjvair.com')
        dev = Client().get(URL, HTTP_HOST='localhost:5173')
        assert dev['X-Cache-Status'] == 'MISS'
        www_url = get_response_data(www)['data']['entries']['pm25']['school_guidelines']['source']['url']
        dev_url = get_response_data(dev)['data']['entries']['pm25']['school_guidelines']['source']['url']
        assert www_url.startswith('http://www.sjvair.com/')
        assert dev_url.startswith('http://localhost:5173/')

    def test_save_invalidates(self):
        Client().get(URL)
        row = DefaultCalibration.objects.get(monitor_type='purpleair', entry_type='pm25')
        with self.captureOnCommitCallbacks(execute=True):
            row.calibration = 'PM25_UnitedStates'
            row.save()

        changed = Client().get(URL)
        assert changed['X-Cache-Status'] == 'MISS'
        entry = get_response_data(changed)['data']['monitors']['purpleair']['entries']['pm25']
        assert entry['default_calibration'] == 'PM25_UnitedStates'

        with self.captureOnCommitCallbacks(execute=True):
            row.delete()
        deleted = Client().get(URL)
        assert deleted['X-Cache-Status'] == 'MISS'
        entry = get_response_data(deleted)['data']['monitors']['purpleair']['entries']['pm25']
        assert entry['published'] is False

    def test_new_release_misses(self):
        Client().get(URL)
        with override_settings(COMMIT_HASH='abc'):
            response = Client().get(URL)
        assert response['X-Cache-Status'] == 'MISS'

    def test_language_gets_its_own_entry(self):
        # The payload renders lazy translated strings (labels, guidelines), so
        # a language must never be served another language's body.
        Client().get(URL, HTTP_ACCEPT_LANGUAGE='en')
        spanish = Client().get(URL, HTTP_ACCEPT_LANGUAGE='es')
        assert spanish['X-Cache-Status'] == 'MISS'
