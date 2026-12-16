from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from camp.apps.hpi.admin import HPI3Admin
from camp.apps.hpi.models import HPI3


class HPI3AdminTests(TestCase):
    fixtures = ['hpi']

    def setUp(self):
        self.user = get_user_model().objects.create_superuser(
            phone='+15595550111', email='admin@example.com', password='pw', full_name='Admin',
        )
        self.client.force_login(self.user)
        self.url = reverse('admin:hpi_hpi3_changelist')
        self.record = HPI3.objects.for_version('2020').for_tract('06019000201').get()

    def test_changelist_loads(self):
        response = self.client.get(self.url)
        assert response.status_code == 200

    def test_census_year_filter_lists_years_and_filters(self):
        response = self.client.get(self.url)
        content = response.content.decode()
        assert 'census year' in content.lower()
        assert '?census_year=2020' in content
        assert '?census_year=2010' in content

        response = self.client.get(self.url, {'census_year': '2010'})
        assert response.status_code == 200
        assert list(response.context['cl'].queryset) == list(HPI3.objects.for_version('2010'))

    def test_sortable_by_census_year_and_percentile(self):
        columns = HPI3Admin.list_display
        for name in ('get_census_year', 'get_hpi_p'):
            response = self.client.get(self.url, {'o': str(columns.index(name) + 1)})
            assert response.status_code == 200

    def test_percentile_shown_as_0_to_100(self):
        self.record.hpi_p = 0.734
        assert HPI3Admin.get_hpi_p(None, self.record) == '73.4'
        self.record.hpi_p = None
        assert HPI3Admin.get_hpi_p(None, self.record) is None
