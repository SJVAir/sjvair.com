from urllib.parse import quote, urlencode

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from camp.utils.beta import is_login_path

User = get_user_model()

GATED_PAGES = [
    '/tools/pesticides/',
    '/tools/emissions/',
    '/tools/pesticides/?year=2023&county=kern',
    '/tools/pesticides/chemicals/?year=2023&county=kern',
    '/tools/pesticides/records/',
    '/tools/emissions/facilities/?sector=oil-gas&year=2022',
    '/tools/emissions/about/',
]


def landing_url(path):
    return f'/tools/?{urlencode({"next": path}, safe='/')}'


@override_settings(EXPLORER_LOGIN_REQUIRED=True)
class ExplorerLoginTests(TestCase):
    fixtures = ['users', 'pesticides-explorer']

    def test_landing_page_is_open_and_offers_signup_and_login(self):
        html = self.client.get('/tools/').content.decode()
        assert reverse('account:signup') in html
        assert reverse('account:login') in html

    def test_every_other_tools_page_redirects_to_the_landing_page(self):
        for path in GATED_PAGES:
            response = self.client.get(path)
            assert response.status_code == 302, path
            assert response['Location'] == landing_url(path), path
            assert response['Cache-Control'] == 'no-store', path

    def test_landing_page_passes_next_to_signup_and_login(self):
        path = '/tools/pesticides/chemicals/?year=2023&county=kern'
        html = self.client.get(landing_url(path)).content.decode()
        encoded = quote(path, safe='/')
        assert f'{reverse("account:signup")}?next={encoded}' in html
        assert f'{reverse("account:login")}?next={encoded}' in html

    def test_landing_page_ignores_a_next_off_tools_or_off_site(self):
        for bad in ('https://evil.example/tools/', '//evil.example/tools/', '/account/'):
            html = self.client.get(f'/tools/?{urlencode({"next": bad})}').content.decode()
            assert 'evil.example' not in html
            assert f'{reverse("account:login")}?next=/tools/"' in html

    @override_settings(BETA_TOOLS_GATE=True)
    def test_landing_page_is_open_with_the_beta_gate_on(self):
        # Production runs both gates: the landing page must not be a beta 404.
        assert self.client.get('/tools/').status_code == 200
        response = self.client.get('/tools/emissions/')
        assert response.status_code == 302
        assert response['Location'] == landing_url('/tools/emissions/')

    def test_htmx_gets_an_hx_redirect(self):
        path = '/tools/pesticides/chemicals/?year=2023'
        response = self.client.get(path, headers={'HX-Request': 'true'})
        assert response.status_code == 200
        assert response['HX-Redirect'] == landing_url(path)
        assert response.content == b''

    def test_signed_in_user_gets_the_pages(self):
        self.client.force_login(User.objects.get(email='user@sjvair.com'))
        for path in ('/tools/pesticides/chemicals/', '/tools/emissions/facilities/', '/tools/emissions/about/'):
            assert self.client.get(path).status_code == 200, path
        html = self.client.get('/tools/').content.decode()
        assert reverse('pesticides:home') in html
        assert reverse('emissions:home') in html

    @override_settings(EXPLORER_LOGIN_REQUIRED=False)
    def test_setting_off_opens_everything(self):
        assert self.client.get('/tools/pesticides/chemicals/').status_code == 200
        assert self.client.get('/tools/emissions/about/').status_code == 200

    def test_api_and_other_pages_are_not_gated(self):
        assert not is_login_path('/api/2.0/pesticides/sections/')
        assert not is_login_path('/tools/')
        assert self.client.get('/api/2.0/pesticides/meta/').status_code == 200
        assert self.client.get('/about/').status_code == 200

    def test_login_and_signup_carry_next_between_them(self):
        path = '/tools/pesticides/chemicals/?year=2023'
        login = self.client.get(f'{reverse("account:login")}?next={quote(path)}').content.decode()
        assert f'name="next" value="{path}"' in login
        assert 'signup/?next=' in login
        signup = self.client.get(f'{reverse("account:signup")}?next={quote(path)}').content.decode()
        assert f'name="next" value="{path}"' in signup
        assert 'login/?next=' in signup
