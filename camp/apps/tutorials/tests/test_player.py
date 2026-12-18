from unittest import mock

import requests

from django.core.cache import cache
from django.template import Template, Context
from django.test import TestCase, override_settings
from django.utils import translation

URL = 'https://example.com/tutorials.json'
BASE = 'https://cdn.example.com/alerts-signup'


def manifest(files=None, title=None):
    if files is None:
        files = {
            'en': {'mp4': f'{BASE}/en/1734200000.mp4', 'poster': f'{BASE}/en/1734200000.jpg'},
            'es': {'mp4': f'{BASE}/es/1734200000.mp4', 'poster': f'{BASE}/es/1734200000.jpg'},
        }
    return {
        'version': 1,
        'videos': {
            'alerts-signup': {
                'title': title or {'en': 'Sign up for text alerts', 'es': 'Regístrese para recibir alertas por texto'},
                'shape': 'portrait',
                'duration': 74,
                'files': files,
            },
        },
    }


def response(data):
    resp = mock.Mock()
    resp.json.return_value = data
    resp.raise_for_status.return_value = None
    return resp


def render(video_id, lang):
    template = Template('{% load tutorials %}{% tutorial_video id %}')
    with translation.override(lang):
        return template.render(Context({'id': video_id}))


@override_settings(TUTORIALS_MANIFEST_URL=URL)
class PlayerTests(TestCase):
    def setUp(self):
        cache.clear()
        patcher = mock.patch('camp.apps.tutorials.manifest.requests.get')
        self.get = patcher.start()
        self.addCleanup(patcher.stop)
        self.get.return_value = response(manifest())

    @override_settings(TUTORIALS_MANIFEST_URL='')
    def test_no_url_no_request(self):
        assert render('alerts-signup', 'en') == ''
        assert not self.get.called

    def test_renders_active_language(self):
        html = render('alerts-signup', 'es')
        assert '<video' in html and 'preload="none"' in html and 'playsinline' in html
        assert 'alerts-signup/es/1734200000.mp4' in html
        assert 'Español' in html and 'English' in html

    def test_unknown_language_falls_back_to_english(self):
        assert 'alerts-signup/en/' in render('alerts-signup', 'tl')

    def test_no_english_and_no_match_renders_nothing(self):
        self.get.return_value = response(manifest(files={
            'es': {'mp4': f'{BASE}/es/1.mp4', 'poster': f'{BASE}/es/1.jpg'},
        }))
        assert render('alerts-signup', 'en') == ''

    def test_missing_id_renders_nothing(self):
        assert render('nope', 'en') == ''

    def test_non_http_mp4_is_skipped(self):
        self.get.return_value = response(manifest(files={
            'en': {'mp4': f'{BASE}/en/1.mp4', 'poster': f'{BASE}/en/1.jpg'},
            'es': {'mp4': 'javascript:alert(1)', 'poster': f'{BASE}/es/1.jpg'},
        }))
        html = render('alerts-signup', 'es')
        assert 'alerts-signup/en/' in html and 'javascript:' not in html

    def test_fetch_error_is_cached_five_minutes(self):
        self.get.side_effect = requests.Timeout()
        with mock.patch('camp.apps.tutorials.manifest.cache.set', wraps=cache.set) as cache_set:
            assert render('alerts-signup', 'en') == ''
            assert render('alerts-signup', 'en') == ''
        assert self.get.call_count == 1
        assert cache_set.call_args.kwargs['timeout'] == 300

    def test_bad_json_renders_nothing(self):
        bad = mock.Mock()
        bad.raise_for_status.return_value = None
        bad.json.side_effect = ValueError('bad json')
        self.get.return_value = bad
        assert render('alerts-signup', 'en') == ''
        cache.clear()
        self.get.return_value = response({'version': 1})
        assert render('alerts-signup', 'en') == ''

    def test_manifest_cached_an_hour(self):
        with mock.patch('camp.apps.tutorials.manifest.cache.set', wraps=cache.set) as cache_set:
            render('alerts-signup', 'en')
            render('alerts-signup', 'es')
        assert self.get.call_count == 1
        assert cache_set.call_args.kwargs['timeout'] == 3600

    def test_single_language_has_no_switch(self):
        self.get.return_value = response(manifest(files={
            'en': {'mp4': f'{BASE}/en/1.mp4', 'poster': f'{BASE}/en/1.jpg'},
        }))
        html = render('alerts-signup', 'en')
        assert '<video' in html
        assert 'Español' not in html

    @override_settings(TUTORIALS_MANIFEST_URL='')
    def test_pages_render(self):
        for path in ('/alerts/', '/app/'):
            assert self.client.get(path).status_code == 200

    def test_title_escaped_and_bad_poster_dropped(self):
        self.get.return_value = response(manifest(
            files={
                'en': {'mp4': f'{BASE}/en/1.mp4', 'poster': 'javascript:alert(1)'},
            },
            title={'en': '<b>"x"</b>'},
        ))
        html = render('alerts-signup', 'en')
        assert '<b>"x"</b>' not in html
        assert '&lt;b&gt;&quot;x&quot;&lt;/b&gt;' in html
        assert 'javascript:' not in html
        assert 'alerts-signup/en/1.mp4' in html

    def test_http_error_renders_nothing_and_caches_five_minutes(self):
        bad = mock.Mock()
        bad.raise_for_status.side_effect = requests.HTTPError('500')
        self.get.return_value = bad
        with mock.patch('camp.apps.tutorials.manifest.cache.set', wraps=cache.set) as cache_set:
            assert render('alerts-signup', 'en') == ''
            assert render('alerts-signup', 'en') == ''
        assert self.get.call_count == 1
        assert cache_set.call_args.kwargs['timeout'] == 300

    def test_bad_json_is_not_refetched(self):
        bad = mock.Mock()
        bad.raise_for_status.return_value = None
        bad.json.side_effect = ValueError('bad json')
        self.get.return_value = bad
        assert render('alerts-signup', 'en') == ''
        assert render('alerts-signup', 'en') == ''
        assert self.get.call_count == 1

    def test_alerts_page_includes_video(self):
        html = self.client.get('/alerts/').content.decode()
        assert 'alerts-signup/en/1734200000.mp4' in html
