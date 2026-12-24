# tests/test_monitor_list_cache.py
import hashlib
from urllib.parse import urlencode

from django.http import QueryDict
from django.core.cache import cache
from django.db import connection
from django.test import TestCase, RequestFactory, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from resticus import http

from camp.api.v2.monitors.endpoints import MonitorList
from camp.utils.test import debug, get_response_data
from camp.utils.views import CachedEndpointMixin

monitor_list = MonitorList.as_view()


class CachedEndpointTests(TestCase):
    def setUp(self):
        self.factory = RequestFactory()
        cache.clear()

    def tearDown(self):
        cache.clear()

    def _call(self, params=None):
        url = reverse('api:v2:monitors:monitor-list')
        if params:
            url = f'{url}?{urlencode(params, doseq=True)}'
        request = self.factory.get(url)
        with CaptureQueriesContext(connection) as ctx:
            response = monitor_list(request)
        return response, len(ctx)

    def test_cache_hit_vs_miss(self):
        # First call = miss (does real DB work)
        resp1, q1 = self._call()
        assert resp1.status_code == 200
        assert q1 > 0
        assert resp1['X-Cache-Status'] == 'MISS'

        # Second call = hit (should be fewer, ideally 0)
        resp2, q2 = self._call()
        assert resp2.status_code == 200
        assert q2 < q1
        assert resp2['X-Cache-Status'] == 'HIT'

    def test_cc_clears_cache(self):
        # Prime the cache
        self._call()               # miss
        _, q_hit = self._call()    # hit

        # _cc forces clear + recompute (more queries than a hit)
        resp_clear, q_clear = self._call({'_cc': 1})
        assert resp_clear.status_code == 200
        assert resp_clear['X-Cache-Status'] == 'BYPASS'
        assert q_clear > q_hit

        # Next call should be a hit again (few queries)
        resp_after, q_after = self._call()
        assert resp_after.status_code == 200
        assert resp_after['X-Cache-Status'] == 'HIT'
        assert q_after < q_clear

    def test_warm_prewarms_cache(self):
        # _warm recomputes and writes without reading cache
        resp_warm, q_warm = self._call({'_warm': 1})
        assert resp_warm.status_code == 200
        assert resp_warm['X-Cache-Status'] == 'REFRESH'
        assert q_warm > 0  # did real work

        # Immediately after, normal call should be a hit
        resp_after, q_after = self._call()
        assert resp_after.status_code == 200
        assert resp_after['X-Cache-Status'] == 'HIT'
        assert q_after < q_warm

    def test_control_params_do_not_change_cache_key(self):
        # Initial miss for foo=1
        resp1, q1 = self._call({'foo': '1'})
        assert resp1.status_code == 200
        assert resp1['X-Cache-Status'] == 'MISS'
        assert q1 >= 0

        # Subsequent hit
        resp2, q2 = self._call({'foo': 1})
        assert resp2.status_code == 200
        assert resp2['X-Cache-Status'] == 'HIT'
        assert q2 == 0

        # _warm should refresh same key
        resp3, q3 = self._call({'foo': '1', '_warm': 1})
        assert resp3.status_code == 200
        assert resp3['X-Cache-Status'] == 'REFRESH'
        assert q3 == q1

        # Confirm it hits again
        resp4, q4 = self._call({'foo': 1})
        assert resp4.status_code == 200
        assert resp4['X-Cache-Status'] == 'HIT'
        assert q4 == q2

    def test_failures_are_not_cached(self):
        # A rejected request used to be cached like any other response, which
        # pinned the error to that querystring for the whole timeout -- on a
        # day-long cache, long after the endpoint would have answered.
        calls = []

        class Base:
            def get(self, request, *args, **kwargs):
                calls.append(1)
                if request.GET.get('bad'):
                    return http.Http400({'error': 'nope'})
                return {'ok': True}

        class Endpoint(CachedEndpointMixin, Base):
            cache_timeout = 600

            def __init__(self, request):
                self.request = request
                self.kwargs = {}

            def is_streaming(self):
                return False

        request = self.factory.get('/x/?bad=1')
        first = Endpoint(request).get(request)
        assert first.status_code == 400
        assert first['X-Cache-Status'] == 'MISS'

        # Same querystring again: recomputed rather than served from cache.
        second = Endpoint(request).get(request)
        assert second.status_code == 400
        assert second['X-Cache-Status'] == 'MISS'
        assert len(calls) == 2

        # A successful result still caches.
        ok_request = self.factory.get('/x/')
        assert Endpoint(ok_request).get(ok_request)['X-Cache-Status'] == 'MISS'
        assert Endpoint(ok_request).get(ok_request)['X-Cache-Status'] == 'HIT'
        assert len(calls) == 3

    def test_cache_key_version_separates_the_entries(self):
        # Bumping the version has to leave the old entry unread: a day-long
        # cache would otherwise keep serving the shape the deploy changed.
        class Endpoint(CachedEndpointMixin):
            def __init__(self, request, version=None):
                self.request = request
                self.kwargs = {}
                if version is not None:
                    self.cache_key_version = version

        request = self.factory.get('/x/?foo=1')
        unversioned = Endpoint(request).get_view_cache_key()
        v1 = Endpoint(request, version=1).get_view_cache_key()
        v2 = Endpoint(request, version=2).get_view_cache_key()

        assert '|v:' not in unversioned
        assert '|v:1|' in v1
        assert len({unversioned, v1, v2}) == 3
        # The version is the only thing that moved.
        assert v1.replace('|v:1', '') == unversioned

    def _timeout_endpoint(self, **attrs):
        class Base:
            def get(self, request, *args, **kwargs):
                return {'ok': True}

        class Endpoint(CachedEndpointMixin, Base):
            cache_timeout = 600

            def __init__(self, request):
                self.request = request
                self.kwargs = {}

            def is_streaming(self):
                return False

        for name, value in attrs.items():
            setattr(Endpoint, name, value)
        return Endpoint

    def test_default_timeout_is_class_attribute(self):
        from unittest.mock import patch
        Endpoint = self._timeout_endpoint()
        request = self.factory.get('/x/')
        with patch('camp.utils.views.cache.set') as cache_set:
            Endpoint(request).get(request)
        assert cache_set.call_args.args[2] == 600

    def test_get_cache_timeout_override_is_used(self):
        from unittest.mock import patch
        Endpoint = self._timeout_endpoint(get_cache_timeout=lambda self, response: 7)
        request = self.factory.get('/x/')
        with patch('camp.utils.views.cache.set') as cache_set:
            Endpoint(request).get(request)
        assert cache_set.call_args.args[2] == 7

    def test_prewarm(self):
        results = CachedEndpointMixin.prewarm_all_registered()
        assert len(results)

        for view_cls, status in results:
            assert status == 200


class CacheWriteFailureTests(TestCase):
    def setUp(self):
        self.factory = RequestFactory()
        cache.clear()

    def test_a_failed_write_serves_the_response_uncached(self):
        # memcached refuses items over 1 MB ("Too large"); that must never
        # turn into a 500 for the reader.
        from unittest.mock import patch

        request = self.factory.get(reverse('api:v2:monitors:monitor-list'))
        with patch('camp.utils.views.cache.set', side_effect=Exception('Too large.')):
            with self.assertLogs('camp.utils.views', level='WARNING') as logs:
                response = monitor_list(request)
        assert response.status_code == 200
        assert response['X-Cache-Status'] == 'MISS'
        assert 'Too large' in logs.output[0]


class EncodedCacheTests(TestCase):
    '''
        cache_encoded caches the encoded JSON body and serves it as a plain
        response. Streaming the cached data re-encoded it into one chunk per
        JSON token (87k for the monitor list), and that per-chunk overhead
        was most of a cache hit's time.
    '''
    def setUp(self):
        self.factory = RequestFactory()
        cache.clear()

    def tearDown(self):
        cache.clear()

    def make_endpoint(self, encoded):
        import datetime
        from decimal import Decimal
        from django.utils import timezone as dj_timezone

        class Base:
            def get(self, request, *args, **kwargs):
                if request.GET.get('bad'):
                    return http.Http400({'error': 'nope'})
                rows = ({'n': i, 'value': Decimal('1.50'), 'name': 'Café "x"'} for i in range(3))
                return {
                    'data': list(rows),
                    'gen': (i for i in range(2)),
                    'when': datetime.datetime(2026, 11, 10, 12, 0, tzinfo=dj_timezone.get_fixed_timezone(-480)),
                }

        class Endpoint(CachedEndpointMixin, Base):
            cache_encoded = encoded
            streaming = True

            def __init__(self, request):
                self.request = request
                self.kwargs = {}

            def is_streaming(self):
                return True

            def streaming_response(self, data, **kwargs):
                kwargs.setdefault('status', 200)
                return http.StreamingJSONResponse(data, **kwargs)

        return Endpoint

    def body(self, response):
        if response.streaming:
            return b''.join(response.streaming_content)
        return response.content

    def test_body_matches_the_streamed_body(self):
        request = self.factory.get('/x/')
        streamed = self.make_endpoint(False)(request).get(request)
        cache.clear()
        encoded = self.make_endpoint(True)(request).get(request)
        assert streamed.streaming and not encoded.streaming
        assert self.body(encoded) == self.body(streamed)
        assert encoded['Content-Type'] == streamed['Content-Type'] == 'application/json'

    def test_hit_serves_the_cached_bytes(self):
        Endpoint = self.make_endpoint(True)
        request = self.factory.get('/x/')
        miss = Endpoint(request).get(request)
        hit = Endpoint(request).get(request)
        assert (miss['X-Cache-Status'], hit['X-Cache-Status']) == ('MISS', 'HIT')
        assert not hit.streaming
        assert hit.content == miss.content
        assert isinstance(cache.get(Endpoint(request).get_view_cache_key()), bytes)

    def test_errors_are_not_encoded_or_cached(self):
        Endpoint = self.make_endpoint(True)
        request = self.factory.get('/x/?bad=1')
        first = Endpoint(request).get(request)
        assert first.status_code == 400
        assert cache.get(Endpoint(request).get_view_cache_key()) is None

    def test_monitor_list_hit_is_not_streamed(self):
        from camp.api.v2.monitors.endpoints import CurrentData
        assert MonitorList.cache_encoded and CurrentData.cache_encoded
        url = reverse('api:v2:monitors:monitor-list')
        miss = monitor_list(self.factory.get(url))
        hit = monitor_list(self.factory.get(url))
        assert hit['X-Cache-Status'] == 'HIT'
        assert not hit.streaming
        assert hit.content == miss.content


class RepeatedParamKeyTests(TestCase):
    """The cache key counts every value of a repeated param (?region=a&region=b), not only the last."""

    def key(self, query):
        view = CachedEndpointMixin()
        view.request = RequestFactory().get(f'/?{query}')
        return view.get_view_cache_key()

    def test_every_value_of_a_repeated_param_counts(self):
        keys = [self.key(query) for query in ('region=a', 'region=b', 'region=a&region=b', 'region=b&region=a')]
        assert len(set(keys)) == 4

    def test_the_key_is_unchanged_without_a_repeated_param(self):
        # What the key hashed before repeated params counted, so entries cached
        # by an earlier release are still found.
        for query in ('region=a', 'b=2&a=1', 'sector=oil-gas%2Cwaste&q=San+Joaquin&bbox=', 'q=Ni%C3%B1os&_cc=1&_warm=1'):
            params = QueryDict(query, mutable=True)
            params.pop('_cc', None)
            params.pop('_warm', None)
            digest = hashlib.sha1(urlencode(params, doseq=True).encode()).hexdigest()
            assert self.key(query) == f'camp.utils.views.CachedEndpointMixin|q:{digest}', query
        assert self.key('') == 'camp.utils.views.CachedEndpointMixin'

    def test_a_plain_dict_of_params_still_works(self):
        view = CachedEndpointMixin()
        view.get_cache_key_params = lambda: {'host': 'x', 'lang': 'en'}
        digest = hashlib.sha1(b'host=x&lang=en').hexdigest()
        assert view.get_view_cache_key() == f'camp.utils.views.CachedEndpointMixin|q:{digest}'
