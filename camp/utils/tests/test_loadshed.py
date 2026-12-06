import time

from django.test import RequestFactory, TestCase, override_settings

from camp.utils import loadshed

EXPLORER = '/tools/emissions/?year=2021&toxics=1'


def started(seconds_ago):
    """An X-Request-Start header (Heroku: ms since the epoch) for a request that arrived `seconds_ago`."""
    return str(int((time.time() - seconds_ago) * 1000))


@override_settings(
    DOMAIN='https://sjvair.com',
    EXPLORER_SHED_QUEUE_SECONDS=2,
    EXPLORER_SHED_QUEUE_SECONDS_INTERNAL=15,
)
class ExplorerLoadShedTests(TestCase):
    def test_explorer_page_that_waited_too_long_is_shed(self):
        response = self.client.get(EXPLORER, HTTP_X_REQUEST_START=started(5))
        assert response.status_code == 503
        assert response['Retry-After'] == str(loadshed.RETRY_AFTER_SECONDS)
        assert response['Cache-Control'] == 'no-store'
        assert response['X-Robots-Tag'] == 'noindex'

    def test_path_only_explorer_page_is_shed_too(self):
        assert self.client.get('/tools/emissions/', HTTP_X_REQUEST_START=started(5)).status_code == 503

    def test_head_is_shed(self):
        assert self.client.head(EXPLORER, HTTP_X_REQUEST_START=started(5)).status_code == 503

    def test_short_wait_passes(self):
        assert self.client.get(EXPLORER, HTTP_X_REQUEST_START=started(0.5)).status_code != 503

    def test_no_header_passes(self):
        assert self.client.get(EXPLORER).status_code != 503

    def test_garbage_header_passes(self):
        assert self.client.get(EXPLORER, HTTP_X_REQUEST_START='soon').status_code != 503

    def test_internal_referer_gets_the_longer_limit(self):
        for referer in ('https://www.sjvair.com/tools/emissions/', 'https://sjvair.com/'):
            response = self.client.get(EXPLORER, HTTP_X_REQUEST_START=started(5), HTTP_REFERER=referer)
            assert response.status_code != 503, referer
        response = self.client.get(
            EXPLORER, HTTP_X_REQUEST_START=started(20), HTTP_REFERER='https://www.sjvair.com/tools/emissions/')
        assert response.status_code == 503

    def test_lookalike_and_external_referers_get_the_short_limit(self):
        for referer in ('https://www.google.com/', 'https://notsjvair.com/', 'https://sjvair.com.evil.example/'):
            response = self.client.get(EXPLORER, HTTP_X_REQUEST_START=started(5), HTTP_REFERER=referer)
            assert response.status_code == 503, referer

    def test_other_paths_are_never_shed(self):
        assert self.client.get('/guidelines/', HTTP_X_REQUEST_START=started(60)).status_code != 503

    def test_post_is_never_shed(self):
        assert self.client.post(EXPLORER, HTTP_X_REQUEST_START=started(60)).status_code != 503

    @override_settings(EXPLORER_SHED_QUEUE_SECONDS=0)
    def test_zero_turns_the_limit_off(self):
        assert self.client.get(EXPLORER, HTTP_X_REQUEST_START=started(60)).status_code != 503

    def test_filtered_page_that_passes_is_noindex(self):
        assert self.client.get(EXPLORER)['X-Robots-Tag'] == 'noindex'

    def test_bare_page_that_passes_is_indexable(self):
        assert 'X-Robots-Tag' not in self.client.get('/tools/emissions/')


class QueueSecondsTests(TestCase):
    def wait(self, header, now=1_800_000_000.0):
        request = RequestFactory().get('/tools/', HTTP_X_REQUEST_START=header)
        return loadshed.queue_seconds(request, now=now)

    def test_units_and_prefix(self):
        assert self.wait('1799999997000') == 3.0          # Heroku: milliseconds
        assert self.wait('t=1799999997000000') == 3.0     # microseconds, t= prefix
        assert self.wait('1799999997') == 3.0             # seconds

    def test_a_stamp_in_the_future_is_zero(self):
        assert self.wait('1800000005000') == 0.0

    def test_missing_or_bad_is_none(self):
        assert loadshed.queue_seconds(RequestFactory().get('/tools/')) is None
        assert self.wait('') is None


class RobotsTxtTests(TestCase):
    def test_robots_txt_disallows_filtered_explorer_pages(self):
        response = self.client.get('/robots.txt')
        assert response.status_code == 200
        assert response['Content-Type'].startswith('text/plain')
        assert 'Disallow: /tools/*?' in response.content.decode()
