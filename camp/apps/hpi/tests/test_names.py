from django.test import TestCase

from camp.apps.hpi.names import county_names, tract_name
from camp.apps.regions.models import Boundary, Region


class NamesTests(TestCase):
    fixtures = ['hpi']

    def setUp(self):
        self.boundary = Boundary.objects.select_related('region').get(pk=2003)
        self.bare = Boundary.objects.select_related('region').get(pk=2004)

    def test_county_names(self):
        assert county_names() == {'019': 'Fresno County'}

    def test_tract_name_with_county(self):
        assert tract_name(self.boundary, {'019': 'Fresno County'}) == 'Census Tract 2.01, Fresno County'

    def test_tract_name_without_county(self):
        assert tract_name(self.boundary, {}) == 'Census Tract 2.01'

    def test_tract_name_without_metadata(self):
        assert tract_name(self.bare, {'019': 'Fresno County'}) == f'Census Tract {self.bare.region.name}'

    def test_county_names_ignore_retired_counties(self):
        Region.all_objects.create(
            name='Old Fresno', slug='old-fresno', type=Region.Type.COUNTY, external_id='06019x',
            metadata={'countyfp': '019', 'namelsad': 'Old Fresno County'},
            retired_at='2020-01-01',
        )
        assert county_names() == {'019': 'Fresno County'}
