from datetime import date

from django.core.cache import cache
from django.test import TestCase

from camp.apps.emissions import areas, schools, stats
from camp.apps.emissions.models import Facility
from camp.apps.emissions.pollutants import get_pollutant
from camp.apps.emissions.tests.test_dairies import make_dairy
from camp.apps.emissions.tests.test_wells import location, make_well, north_of
from camp.apps.regions.models import Location, Region


class SchoolSitesTestCase(TestCase):
    fixtures = ['regions.yaml', 'emissions.yaml']

    def setUp(self):
        cache.clear()
        self.fresno = Region.objects.get(type=Region.Type.COUNTY, slug='fresno')
        self.kern = Region.objects.get(type=Region.Type.COUNTY, slug='kern')
        self.plant = Facility.objects.get(name='TEST PLANT')  # census point, (-119.787, 36.737)
        # 500 ft and 1,200 ft north of TEST PLANT, and a center well clear of it.
        self.close = location('CLOSE ELEMENTARY', north_of(self.plant.point, 500))
        self.quarter = location('QUARTER CARE', north_of(self.plant.point, 1200), type=Location.Type.CHILD_CARE)
        self.far = location('FAR HIGH', north_of(self.plant.point, 9000))
        make_dairy(9001, 'NEAR DAIRY', (self.plant.point.x, self.plant.point.y + 0.01), self.fresno,
                   herds={2023: {'milk_cows': 500}})
        make_well('0401900001', north_of(self.plant.point, 2000), self.fresno)

    def scope(self, **kwargs):
        return stats.Scope(year=2024, county=None, pollutant=get_pollutant('nox'), **kwargs)

    def rows(self, **filters):
        return {row['name']: row for row in schools.area_sites(areas.RegionArea(self.fresno), self.scope(), **filters)}


class SiteIndexTests(SchoolSitesTestCase):
    def test_counts_each_source_at_its_distance(self):
        rows = self.rows()
        close, quarter, far = rows['CLOSE ELEMENTARY'], rows['QUARTER CARE'], rows['FAR HIGH']
        # Facilities count within 1,000 ft only: QUARTER, at 1,200 ft, has none.
        assert (close['notice'], quarter['notice'], far['notice']) == (1, 0, 0)
        assert 'quarter' not in close
        # The well is 1,500 ft from CLOSE and 800 ft from QUARTER: both within 3,200 ft; FAR is 7,000 ft away.
        assert (close['wells'], quarter['wells'], far['wells']) == (1, 1, 0)
        # The dairy is ~0.69 mi north of the plant: within a mile of CLOSE and QUARTER, ~1.02 mi from FAR.
        assert (close['dairies'], quarter['dairies'], far['dairies']) == (1, 1, 0)
        assert close['value'] is not None and quarter['value'] is None and far['value'] is None

    def test_an_untrusted_point_doesnt_count(self):
        Facility.objects.filter(pk=self.plant.pk).update(point_source='maptiler')
        assert self.rows()['CLOSE ELEMENTARY']['notice'] == 0

    def test_filters_and_sort(self):
        assert list(self.rows(type='child-care')) == ['QUARTER CARE']
        assert set(self.rows(q='high')) == {'FAR HIGH'}
        Location.objects.filter(pk=self.far.pk).update(point=north_of(self.plant.point, 40000))
        cache.clear()
        assert 'FAR HIGH' not in self.rows(near=True)
        names = [row['name'] for row in schools.area_sites(areas.RegionArea(self.fresno), self.scope(), sort='-notice')]
        assert names[0] == 'CLOSE ELEMENTARY'
        names = [row['name'] for row in schools.area_sites(areas.RegionArea(self.fresno), self.scope(), sort='name')]
        assert names == sorted(names)

    def test_a_retired_site_is_left_out(self):
        self.close.retire(date(2026, 10, 1))
        assert 'CLOSE ELEMENTARY' not in self.rows()
        assert self.close.pk not in schools.site_index()

    def test_summary(self):
        summary = schools.site_summary(list(self.rows().values()))
        assert summary == {'schools': 2, 'child_care': 1, 'notice': 1, 'wells': 2, 'dairies': 2}


class SchoolsTabTests(SchoolSitesTestCase):
    def test_the_tab(self):
        url = self.fresno.get_emissions_tab_url('schools')
        content = self.client.get(url, {'year': '2024', 'pollutant': 'nox'}).content.decode()
        assert 'site-table' in content and 'CLOSE ELEMENTARY' in content
        assert 'Near a facility · 1,000 ft' in content and '(¼ mile)' not in content
        # Under the map, in its column; the count and the CSV button over the table, as on every data table.
        assert content.index('facility-map map-canvas') < content.index('class="table-toolbar"') < content.index('site-table')
        assert 'Showing 1&ndash;3 of 3 sites' in content and '<span>Download CSV</span>' in content
        assert '<small class="sort-note">(1,000 ft)</small>' in content
        narrowed = self.client.get(url, {'year': '2024', 'q': 'close', 'pollutant': 'nox'}).content.decode()
        assert 'Showing 1&ndash;1 of 1 site <span class="has-text-grey">(3 in all)</span>' in narrowed
        assert f'href="{url}' in self.client.get(self.fresno.get_emissions_url()).content.decode()
        response = self.client.get(url, {'format': 'csv', 'year': '2024', 'pollutant': 'nox'})
        assert response['Content-Type'] == 'text/csv'
        lines = response.content.decode().strip().splitlines()
        assert lines[0].startswith('name,type,city,latitude,longitude,facilities_within_1000ft,nox_tons_per_year_within_1000ft_2024') and len(lines) == 4

    def test_a_city_column_where_the_sites_span_cities(self):
        url = self.fresno.get_emissions_tab_url('schools')
        # One city (or none) among the sites: no column, as on the pesticides Schools tab.
        assert 'sort=city' not in self.client.get(url, {'year': '2024'}).content.decode()
        Location.objects.filter(pk=self.close.pk).update(city_name='Fresno')
        Location.objects.filter(pk=self.far.pk).update(city_name='Clovis')
        cache.clear()
        content = self.client.get(url, {'year': '2024', 'sort': 'city'}).content.decode()
        table = content[content.index('site-table'):content.index('</table>', content.index('site-table'))]
        assert 'sort=-city' in table and '>City <span class="icon' in table
        # By city, A to Z, a site without one last.
        assert table.index('FAR HIGH') < table.index('CLOSE ELEMENTARY') < table.index('QUARTER CARE')
        assert 'data-label="City">Clovis</td>' in table

    def test_the_map_shows_the_filtered_sites(self):
        import html
        import json
        from camp.apps.emissions.tests.test_views import map_data
        url = self.fresno.get_emissions_tab_url('schools')
        def mapped(**params):
            content = self.client.get(url, {'year': '2024', **params}).content.decode()
            return {feature['properties']['name'] for feature in json.loads(html.unescape(map_data(content, 'nearby')))['features']}
        everything = mapped()
        assert 'CLOSE ELEMENTARY' in everything and len(everything) == 3
        assert mapped(q='close') == {'CLOSE ELEMENTARY'}

    def test_no_tab_without_sites(self):
        content = self.client.get(self.kern.get_emissions_url()).content.decode()
        assert self.kern.get_emissions_tab_url('schools') not in content

    def test_near_me(self):
        from django.urls import reverse
        content = self.client.get(reverse('emissions:near-me-schools'), {'lat': '36.737', 'lng': '-119.787', 'radius': '1'}).content.decode()
        assert 'CLOSE ELEMENTARY' in content and 'FAR HIGH' not in content


class SchoolDistrictTests(SchoolSitesTestCase):
    """The shared district pieces (regions.schools) on the emissions Schools tab, linking emissions pages."""

    def setUp(self):
        super().setUp()
        from camp.apps.emissions.tests.test_areas import AROUND_PLANT, make
        self.district = make(Region.Type.SCHOOL_DISTRICT, 'Plant Unified', AROUND_PLANT)
        Region.objects.filter(pk=self.district.pk).update(external_id='1062166')
        Location.objects.filter(pk=self.close.pk).update(
            metadata={'district_code': '1062166', 'district_name': 'Plant Unified'}, school_district=self.district)
        Location.objects.filter(pk=self.quarter.pk).update(source='cdss-ccl', school_district=self.district)

    def test_rows_carry_the_run_by_district_and_a_display_name(self):
        rows = self.rows()
        close = rows['CLOSE ELEMENTARY']
        assert close['run_by_name'] == 'Plant Unified' and close['run_by_url'] == self.district.get_emissions_url()
        # Child care names none, so it's filed under the district it sits in; CDSS's capitals are tamed.
        quarter = rows['QUARTER CARE']
        assert quarter['district_sqid'] == self.district.sqid and quarter['display_name'] == 'Quarter Care'
        assert set(self.rows(district=self.district.sqid)) == {'CLOSE ELEMENTARY', 'QUARTER CARE'}

    def test_the_tab_has_the_districts_box_and_the_run_by_link(self):
        content = self.client.get(self.fresno.get_emissions_tab_url('schools'), {'year': '2024'}).content.decode()
        assert 'school-districts-box' in content and 'School districts here' in content
        assert f'<a href="{self.district.get_emissions_url()}">Plant Unified</a></span>' in content
        # Sites filed under two districts (the fixture's Fresno Unified too): the district filter shows.
        assert 'All districts' in content and f'value="{self.district.sqid}"' in content
        # Not on the district's own page.
        content = self.client.get(self.district.get_emissions_tab_url('schools'), {'year': '2024'}).content.decode()
        assert 'site-table' in content and 'school-districts-box' not in content


class LocationsMapTests(SchoolSitesTestCase):
    """The main map and an area's Overview are locations maps (views.locations_layers); dataset pages aren't."""

    def test_schools_endpoint(self):
        from django.urls import reverse
        body = self.client.get(reverse('api:v2:emissions:schools-geojson')).json()
        assert body['types'] == ['public_school', 'private_school', 'child_care']
        sites = {row[4]: row for row in body['sites']}
        assert body['types'][sites['QUARTER CARE'][3]] == 'child_care' and len(sites['CLOSE ELEMENTARY']) == 5

    def test_schools_endpoint_leaves_out_retired_sites(self):
        from django.urls import reverse
        self.quarter.retire(date(2026, 10, 1))
        body = self.client.get(reverse('api:v2:emissions:schools-geojson')).json()
        assert 'QUARTER CARE' not in {row[4] for row in body['sites']}

    def test_the_main_map_opens_on_a_scope_county(self):
        from django.urls import reverse
        from camp.apps.emissions.tests.test_views import map_data
        content = self.client.get(reverse('emissions:map'), {'county': 'fresno'}).content.decode()
        assert map_data(content, 'outline-url') == reverse('api:v2:regions:region-detail', args=[self.fresno.sqid])
        assert map_data(content, 'bounds') == ','.join(f'{v:.4f}' for v in self.fresno.boundary.geometry.extent)
        assert f'region={self.fresno.sqid}' in map_data(content, 'dairies-url')
        valley = self.client.get(reverse('emissions:map')).content.decode()
        assert map_data(valley, 'outline-url') == '' and 'region=' not in map_data(valley, 'dairies-url')

    def test_which_maps_are_locations_maps(self):
        from django.urls import reverse
        from camp.apps.emissions.tests.test_views import map_data
        main = self.client.get(reverse('emissions:map')).content.decode()
        assert map_data(main, 'locations') == '1' and map_data(main, 'schools') == '1' and map_data(main, 'dairies') == '1'
        assert map_data(main, 'wells') == '1' and map_data(main, 'wells-default') == '1'  # every legend layer starts on
        overview = self.client.get(self.fresno.get_emissions_url()).content.decode()
        assert map_data(overview, 'locations') == '1' and f'region={self.fresno.sqid}' in map_data(overview, 'dairies-url')
        facilities = self.client.get(self.fresno.get_emissions_tab_url('facilities')).content.decode()
        assert map_data(facilities, 'locations') == '' and map_data(facilities, 'schools-url') == ''
        off = self.client.get(reverse('emissions:map'), {'schools': '0'}).content.decode()
        assert map_data(off, 'schools') == ''
        # The Schools tab maps what its table counts: the dairies on, in the
        # Overview's colors; its sites are its own dots, not the schools layer.
        schools_tab = self.client.get(self.fresno.get_emissions_tab_url('schools'), {'year': '2024'}).content.decode()
        assert map_data(schools_tab, 'locations') == '1' and map_data(schools_tab, 'dairies') == '1'
        assert f'region={self.fresno.sqid}' in map_data(schools_tab, 'dairies-url')
        assert map_data(schools_tab, 'schools-url') == '' and map_data(schools_tab, 'nearby')
