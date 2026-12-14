import json
import re

from django.core.cache import cache
from django.test import RequestFactory, TestCase
from django.urls import reverse

from camp.apps.emissions import cepam, views
from camp.apps.emissions.models import CountyInventory
from camp.apps.emissions.tests.test_areas import AROUND_PLANT, make
from camp.apps.regions.models import Region


def map_data(content, key):
    match = re.search(rf'class="facility-map map-canvas"[^>]*data-{key}="([^"]*)"', content)
    return match.group(1) if match else None


class RegionPageTests(TestCase):
    fixtures = ['regions.yaml', 'emissions.yaml']

    def setUp(self):
        cache.clear()
        self.fresno = Region.objects.get(type=Region.Type.COUNTY, slug='fresno')

    def get(self, region, params=None, status=200):
        response = self.client.get(region.get_emissions_url(), params or {})
        assert response.status_code == status, response.status_code
        return response.content.decode()

    def test_county_page(self):
        content = self.get(self.fresno, {'year': '2024'})
        assert '<h1' in content and 'Fresno County' in content
        assert 'Test Plant' in content
        # The county picker switches pages rather than scoping by ?county=.
        assert 'data-scope="county"' in content
        assert map_data(content, 'areas') == '1'
        assert map_data(content, 'level') == 'tract'
        assert map_data(content, 'outline-url') == reverse('api:v2:regions:region-detail', args=[self.fresno.sqid])

    def test_city_page_counts_by_point(self):
        city = Region.objects.get(type=Region.Type.CITY, slug='fresno')
        content = self.get(city, {'year': '2024'})
        assert 'Test Plant' in content
        assert map_data(content, 'level') == 'tract'

    def test_urban_area_and_cdp_pages(self):
        for region_type, kind in ((Region.Type.URBAN_AREA, 'Urban area'), (Region.Type.CDP, 'Community')):
            name = f'Plantville {region_type}'
            region = make(region_type, name, AROUND_PLANT)
            content = self.get(region, {'year': '2024'})
            # The h1 (plain name) comes first, its type/county/population
            # line below it; the <title>/breadcrumb add the type since a
            # community layer's name alone is ambiguous (a city and an
            # urban area can share a name).
            assert f'<h1 class="mb-1">{name}</h1>' in content
            assert f'<p class="identifiers has-text-grey">\n        {kind} · Fresno County' in content
            assert f'<title>{name} ({kind}) | ' in content
            assert f'<a aria-current="page">{name} ({kind})</a>' in content
            assert 'Test Plant' in content
            assert map_data(content, 'level') == 'tract'

    def test_tract_page(self):
        tract = make(Region.Type.TRACT, '06019000100', AROUND_PLANT, population=4321)
        tract.metadata = {**tract.metadata, 'namelsad': 'Census Tract 1'}
        tract.save(update_fields=['metadata'])
        content = self.get(tract, {'year': '2024'})
        assert 'Census Tract 1' in content and '4,321' in content
        assert 'Test Plant' in content
        assert map_data(content, 'areas') == ''  # the finest level: Facilities only

    def test_retired_tracts_and_other_types_404(self):
        old = make(Region.Type.TRACT, 'Old', AROUND_PLANT, version='2010')
        self.get(old, status=404)
        district = Region.objects.create(name='SJV APCD', slug='sjv-apcd', type=Region.Type.AIR_DISTRICT)
        response = self.client.get(reverse('emissions:region', args=[district.sqid, district.slug]))
        assert response.status_code == 404

    def test_redirects(self):
        wrong = reverse('emissions:region', args=[self.fresno.sqid, 'wrong']) + '?year=2024'
        response = self.client.get(wrong)
        assert response.status_code == 301 and response['Location'] == self.fresno.get_emissions_url() + '?year=2024'
        response = self.client.get(reverse('emissions:region-redirect', args=[self.fresno.sqid]))
        assert response.status_code == 301 and response['Location'] == self.fresno.get_emissions_url()

    def test_view_level_and_measure_from_the_url(self):
        content = self.get(self.fresno, {'view': 'areas', 'level': 'tract', 'measure': 'total'})
        assert (map_data(content, 'view'), map_data(content, 'level'), map_data(content, 'measure')) == ('areas', 'tract', 'total')
        content = self.get(self.fresno, {'view': 'bogus', 'level': 'mtrs', 'measure': 'x'})
        assert (map_data(content, 'view'), map_data(content, 'level'), map_data(content, 'measure')) == ('facilities', 'tract', 'density')

    def test_the_map_knows_the_page_default_level(self):
        # The map leaves the default level out of the URLs it writes, so it
        # needs the page's default even when the URL chose another level.
        content = self.get(self.fresno, {'view': 'areas', 'level': 'zipcode'})
        assert (map_data(content, 'level'), map_data(content, 'default-level')) == ('zipcode', 'tract')
        city = Region.objects.get(type=Region.Type.CITY, slug='fresno')
        content = self.get(city, {'level': 'county'})
        assert (map_data(content, 'level'), map_data(content, 'default-level')) == ('county', 'tract')


    def test_county_page_context_bar_names_its_own_county(self):
        CountyInventory.objects.create(county=self.fresno, year=2024, inventory=cepam.INVENTORY,
                                       source_type='mobile', eic='723', nox=1.0)
        content = self.get(self.fresno, {'year': '2024', 'county': 'kern', 'pollutant': 'nox'})
        bar = re.search(r'<div class="box emissions-context">(.*?)</div>', content, re.S).group(1)
        assert 'Fresno County' in bar and 'Kern County' not in bar
        assert 'these counties' not in bar

    def test_stray_county_is_dropped_from_picker_links(self):
        content = self.get(self.fresno, {'year': '2024', 'county': 'kern'})
        hrefs = re.findall(r'href="([^"]*)"', content)
        assert [href for href in hrefs if 'year=' in href]  # the pickers are there
        assert not [href for href in hrefs if 'county=' in href]

    def county_menu(self, content):
        return re.search(r'<div class="dropdown-menu" id="scope-menu-county">(.*?)</div>\s*</div>', content, re.S).group(1)

    def test_county_picker_switches_county_on_the_same_tab(self):
        kern = Region.objects.get(type=Region.Type.COUNTY, slug='kern')
        response = self.client.get(self.fresno.get_emissions_tab_url('facilities'), {'toxics': '1', 'page': '2', 'buffer': '1'})
        content = response.content.decode()
        menu = self.county_menu(content)
        assert f'href="{kern.get_emissions_tab_url("facilities")}?toxics=1"' in menu
        assert f'href="{reverse("emissions:facility-list")}?toxics=1">All counties' in menu
        assert f'href="{self.fresno.get_emissions_tab_url("facilities")}?toxics=1" aria-current="page"' in menu
        assert 'county=' not in menu
        assert '<span class="explorer-scope-label">Fresno</span>' in content

    def test_county_picker_keeps_the_table_subview(self):
        kern = Region.objects.get(type=Region.Type.COUNTY, slug='kern')
        response = self.client.get(self.fresno.get_emissions_tab_url('facilities') + 'table/', {'year': '2024'})
        menu = self.county_menu(response.content.decode())
        assert f'href="{kern.get_emissions_tab_url("facilities")}table/?year=2024"' in menu
        assert f'href="{reverse("emissions:facility-list-table")}?year=2024">All counties' in menu

    def test_city_page_county_picker_defaults_to_its_county(self):
        city = Region.objects.get(type=Region.Type.CITY, slug='fresno')
        content = self.get(city, {'year': '2024'})
        menu = self.county_menu(content)
        assert f'href="{self.fresno.get_emissions_url()}?year=2024" aria-current="page"' in menu
        assert f'href="{reverse("emissions:home")}?year=2024">All counties' in menu
        assert '<span class="explorer-scope-label">Fresno</span>' in content

    def test_short_url_of_a_retired_tract_404s(self):
        old = make(Region.Type.TRACT, 'Old', AROUND_PLANT, version='2010')
        response = self.client.get(reverse('emissions:region-redirect', args=[old.sqid]))
        assert response.status_code == 404


class AB617PageTests(TestCase):
    """
    An AB 617 community's own region page: it gets the same page as a city
    or CDP (membership by point, map level, community card, etc. all come
    from RegionPage/AreaPage/RegionArea for free), plus its own top-of-page
    notice.
    """
    fixtures = ['regions.yaml', 'emissions.yaml']

    def setUp(self):
        cache.clear()

    def make_community(self, **metadata):
        return make(Region.Type.AB617_COMMUNITY, 'Shafter', AROUND_PLANT, metadata=metadata)

    def test_page_renders_like_any_other_area_page(self):
        community = self.make_community(cerp_selected_year='2018')
        response = self.client.get(community.get_emissions_url(), {'year': '2024'})
        assert response.status_code == 200
        content = response.content.decode()
        assert '<h1 class="mb-1">Shafter</h1>' in content
        assert 'AB 617 Community · selected by CARB in 2018 · Fresno County' in content
        assert 'Test Plant' in content
        assert map_data(content, 'level') == 'tract'
        # Shafter the city (fixture) and Shafter the AB 617 community share a
        # name -- the <title>/breadcrumb disambiguates, the h1 doesn't.
        assert f'<title>Shafter (AB 617 Community) | ' in content
        assert '<a aria-current="page">Shafter (AB 617 Community)</a>' in content

    def test_notice_with_year_and_both_links(self):
        community = self.make_community(
            cerp_selected_year='2018', community_url='https://community.valleyair.org/shafter',
            storymaps_url='https://storymaps.arcgis.com/shafter',
        )
        content = self.client.get(community.get_emissions_url(), {'year': '2024'}).content.decode()
        assert 'selected by CARB in 2018' in content
        assert 'href="https://community.valleyair.org/shafter"' in content
        assert '>Community page</a>' in content
        assert 'href="https://storymaps.arcgis.com/shafter"' in content and '>CARB story map</a>' in content

    def test_notice_omits_missing_year_and_empty_storymaps(self):
        community = self.make_community(cerp_selected_year='', community_url='https://community.valleyair.org/shafter', storymaps_url='')
        content = self.client.get(community.get_emissions_url(), {'year': '2024'}).content.decode()
        assert 'AB 617 Community · Fresno County' in content
        assert 'selected by CARB in' not in content
        assert 'storymaps.arcgis.com' not in content

    def test_no_notice_off_an_ab617_page(self):
        fresno = Region.objects.get(type=Region.Type.COUNTY, slug='fresno')
        content = self.client.get(fresno.get_emissions_url(), {'year': '2024'}).content.decode()
        assert 'ab617-notice' not in content

    def test_dairies_subpage_also_exists(self):
        community = self.make_community()
        response = self.client.get(community.get_emissions_dairies_url())
        assert response.status_code == 200


class WithinSectionTests(TestCase):
    """
    The shared "In and around" include (camp/templates/regions/includes/
    within.html, camp.apps.regions.nearby.regions_within) on emissions'
    region Overviews: it must link this explorer, not the pesticides one it's
    shared with (M10), and stay off a near-me page (a point, not a region).
    """
    fixtures = ['regions.yaml', 'emissions.yaml']

    def setUp(self):
        cache.clear()
        self.fresno = Region.objects.get(type=Region.Type.COUNTY, slug='fresno')
        self.fresno_city = Region.objects.get(type=Region.Type.CITY, slug='fresno')

    def within_section(self, content):
        match = re.search(r'<section class="within mt-6" id="in-and-around">(.*?)</section>', content, re.S)
        assert match, 'no "In and around" section rendered'
        return match.group(1)

    def test_county_page_links_emissions_not_pesticides(self):
        content = self.client.get(self.fresno.get_emissions_url(), {'year': '2024'}).content.decode()
        section = self.within_section(content)
        assert 'In Fresno County' in section
        assert '/tools/emissions/region/' in section
        assert '/tools/pesticides/' not in section

    def test_community_page_links_emissions_not_pesticides(self):
        content = self.client.get(self.fresno_city.get_emissions_url(), {'year': '2024'}).content.decode()
        section = self.within_section(content)
        assert '/tools/emissions/region/' in section
        assert '/tools/pesticides/' not in section

    def test_near_me_page_has_no_section(self):
        response = self.client.get(
            reverse('emissions:near-me'),
            {'lat': '36.737', 'lng': '-119.787', 'radius': '1', 'label': 'near Fresno', 'year': '2024'},
        )
        content = response.content.decode()
        assert 'class="within' not in content

    def test_a_region_page_lists_an_overlapping_ab617_community(self):
        community = make(Region.Type.AB617_COMMUNITY, 'Shafter', AROUND_PLANT)
        content = self.client.get(self.fresno_city.get_emissions_url(), {'year': '2024'}).content.decode()
        section = self.within_section(content)
        assert 'Shafter' in section and community.get_emissions_url() in section
        assert 'AB 617' in section

    def test_an_ab617_page_lists_the_city_and_county_it_is_in(self):
        community = make(Region.Type.AB617_COMMUNITY, 'Shafter', AROUND_PLANT)
        content = self.client.get(community.get_emissions_url(), {'year': '2024'}).content.decode()
        section = self.within_section(content)
        assert self.fresno_city.name in section and self.fresno_city.get_emissions_url() in section
        assert self.fresno.name in section and self.fresno.get_emissions_url() in section


class CounterpartSwitchTests(TestCase):
    """The header's switch to the same town on its other layer, as the pesticides header has it."""
    fixtures = ['regions.yaml', 'emissions.yaml']

    def test_a_city_and_its_urban_area_switch_on_the_same_tab(self):
        city = Region.objects.get(type=Region.Type.CITY, slug='fresno')
        urban = make(Region.Type.URBAN_AREA, city.name, city.boundary.geometry.wkt)
        # The scope rides along (the default year doesn't show in it).
        content = self.client.get(city.get_emissions_tab_url('facilities'), {'pollutant': 'rog'}).content.decode()
        assert f'class="button is-small is-rounded area-switch" href="{urban.get_emissions_tab_url("facilities")}?pollutant=rog"' in content
        assert 'Switch to urban area' in content
        content = self.client.get(urban.get_emissions_url()).content.decode()
        assert f'href="{city.get_emissions_url()}"' in content and 'Switch to city limits' in content

    def test_no_switch_without_a_match(self):
        county = Region.objects.get(type=Region.Type.COUNTY, slug='fresno')
        content = self.client.get(county.get_emissions_url()).content.decode()
        assert 'area-switch' not in content
        # And a county's line skips its type: the name already ends in "County".
        line = content[content.index('class="identifiers has-text-grey">'):]
        line = line[:line.index('</p>')]
        assert 'County' not in line.split('>', 1)[1]


class SharedHeaderTests(TestCase):
    """The header line pesticides shares (regions.headers): a near-me page names its radius."""
    fixtures = ['regions.yaml', 'emissions.yaml']

    def test_near_me_reads_within_its_radius(self):
        content = self.client.get(reverse('emissions:near-me'), {'lat': '36.737', 'lng': '-119.787', 'radius': '3'}).content.decode()
        line = content[content.index('class="identifiers has-text-grey">'):]
        assert 'Within 3 miles' in line[:line.index('</p>')] and 'Near me' not in line[:line.index('</p>')]


class FilterBoxOrderTests(TestCase):
    """
    A Valley-wide map tab's filter box: its search, then Search by location
    into the same tab of a place, then its own filters. A place's own tab has
    no Search by location: the page is the place.
    """
    fixtures = ['regions.yaml', 'emissions.yaml']

    def box(self, url):
        content = self.client.get(url, {'year': '2023'}).content.decode()
        start = content.index('class="explorer-filters box"')
        return content, content[start:content.index('</form>', start)]

    def test_the_valley_tab_searches_then_finds_a_place(self):
        fresno = Region.objects.get(type=Region.Type.COUNTY, slug='fresno')
        content, box = self.box(reverse('emissions:facility-list'))
        assert box.index('id="facility-q"') < box.index('Search by location') < box.index('id="facility-sector"')
        assert f'data-near-url="{reverse("emissions:near-me-facilities")}"' in box
        assert fresno.get_emissions_tab_url('facilities') in content  # the places land on their own Facilities tab

    def test_a_place_tab_has_no_location_search(self):
        fresno = Region.objects.get(type=Region.Type.COUNTY, slug='fresno')
        for tab in ('facilities', 'oil-gas', 'methane', 'schools'):
            response = self.client.get(fresno.get_emissions_tab_url(tab), {'year': '2023'})
            assert response.status_code == 200, tab
            assert 'find-area-query' not in response.content.decode(), tab
        content = self.client.get(fresno.get_emissions_tab_url('facilities'), {'year': '2023'}).content.decode()
        assert 'id="facility-q"' in content and 'Search by location' not in content
        near = self.client.get(reverse('emissions:near-me-facilities'), {'lat': '36.737', 'lng': '-119.787', 'radius': '1'}).content.decode()
        assert 'id="facility-q"' in near and 'find-area-query' not in near

    def test_the_dairy_pages(self):
        from camp.apps.emissions.tests.test_dairies import make_dairies
        make_dairies()
        cache.clear()
        fresno = Region.objects.get(type=Region.Type.COUNTY, slug='fresno')
        _, box = self.box(reverse('emissions:dairy-list'))
        assert box.index('id="dairy-q"') < box.index('Search by location')
        assert f'data-near-url="{reverse("emissions:near-me-dairies")}"' in box
        content, box = self.box(fresno.get_emissions_dairies_url())
        assert 'id="dairy-q"' in box and 'find-area-query' not in content


class CommunityRedirectTests(TestCase):
    """The Community tab is gone: its addresses go to the Overview's In and around, query kept."""
    fixtures = ['regions.yaml', 'emissions.yaml']

    def test_a_region_community_tab_redirects(self):
        fresno = Region.objects.get(type=Region.Type.COUNTY, slug='fresno')
        response = self.client.get(f"{fresno.get_emissions_url()}community/", {'year': '2024'})
        assert response.status_code == 301
        assert response['Location'] == f'{fresno.get_emissions_url()}?year=2024#in-and-around'

    def test_a_near_me_community_tab_redirects(self):
        response = self.client.get('/tools/emissions/near/community/', {'lat': '36.737', 'lng': '-119.787', 'radius': '1'})
        assert response.status_code == 301
        assert response['Location'] == f"{reverse('emissions:near-me')}?lat=36.737&lng=-119.787&radius=1#in-and-around"

    def test_no_community_tab(self):
        fresno = Region.objects.get(type=Region.Type.COUNTY, slug='fresno')
        content = self.client.get(fresno.get_emissions_url(), {'year': '2024'}).content.decode()
        tabs = content[content.index('class="tabs area-tabs"'):]
        tabs = tabs[:tabs.index('</nav>')]
        assert '/community/' not in tabs and '>Community<' not in tabs


class NearMeTests(TestCase):
    fixtures = ['regions.yaml', 'emissions.yaml']

    def setUp(self):
        cache.clear()
        self.url = reverse('emissions:near-me')

    def test_page(self):
        response = self.client.get(self.url, {'lat': '36.737', 'lng': '-119.787', 'radius': '1', 'label': 'near Fresno', 'year': '2024'})
        assert response.status_code == 200
        content = response.content.decode()
        assert 'Within 1 mile of Fresno' in content and 'Test Plant' in content
        assert map_data(content, 'radius') == '1'
        assert map_data(content, 'center') == '36.7370,-119.7870'
        assert map_data(content, 'default-level') == 'tract'

    def test_bad_input_bounces_to_the_find_form(self):
        home = reverse('emissions:home') + '?find=1'
        for params in ({}, {'lat': 'x', 'lng': '1'}, {'lat': '36.7', 'lng': '-119.7', 'radius': '2'},
                       {'lat': '91', 'lng': '0'}, {'lat': 'nan', 'lng': '-119.7'},
                       {'lat': '47.6', 'lng': '-122.3'}):  # Seattle: outside every covered county
            response = self.client.get(self.url, params)
            assert response.status_code == 302 and response['Location'] == home, params

    def test_long_label_is_cut(self):
        response = self.client.get(self.url, {'lat': '36.737', 'lng': '-119.787', 'label': 'x' * 500})
        assert 'x' * 121 not in response.content.decode()

    def test_title_drops_a_leading_near(self):
        response = self.client.get(self.url, {'lat': '36.737', 'lng': '-119.787', 'label': 'Near East Main Street, Fresno'})
        content = response.content.decode()
        assert 'Within 1 mile of East Main Street, Fresno' in content
        assert 'of Near' not in content and 'of near' not in content


class FindAreaTests(TestCase):
    fixtures = ['regions.yaml', 'emissions.yaml']

    def test_home_has_the_search_box_without_tracts(self):
        cache.clear()
        make(Region.Type.TRACT, '06019000100', AROUND_PLANT)
        content = self.client.get(reverse('emissions:home')).content.decode()
        assert f'data-near-url="{reverse("emissions:near-me")}"' in content
        places = json.loads(re.search(r'id="find-area-places"[^>]*>(.*?)</script>', content, re.S).group(1))
        assert {place['type'] for place in places} <= {'county', 'city', 'urban_area', 'cdp', 'zipcode', 'school_district'}
        fresno = next(place for place in places if place['name'] == 'Fresno County')
        assert fresno['url'] == Region.objects.get(type='county', slug='fresno').get_emissions_url()

    def test_every_community_layer_is_listed_labeled(self):
        # No de-duplication across layers: a city and an urban area of the
        # same name are both listed; a CDP reads as a "Community".
        cache.clear()
        make(Region.Type.URBAN_AREA, 'Fresno', AROUND_PLANT)
        make(Region.Type.CDP, 'Plantville', AROUND_PLANT)
        labels = {(place['name'], place['type_label']) for place in views.find_area_places()}
        assert {('Fresno', 'City'), ('Fresno', 'Urban area'), ('Plantville', 'Community')} <= labels

    def test_jump_links_leave_the_county_out(self):
        cache.clear()
        content = self.client.get(reverse('emissions:home'), {'county': 'kern', 'year': '2024'}).content.decode()
        jumps = re.search(r'<p class="find-area-counties">(.*?)</p>', content, re.S).group(1)
        hrefs = re.findall(r'href="([^"]*)"', jumps)
        assert hrefs and all('county=' not in href for href in hrefs)

    def test_ab617_community_is_findable_and_labeled_distinctly(self):
        cache.clear()
        make(Region.Type.AB617_COMMUNITY, 'Shafter', AROUND_PLANT)
        labels = {(place['name'], place['type_label']) for place in views.find_area_places()}
        assert ('Shafter', 'AB 617 community') in labels

    def test_places_per_url_name_are_cached_apart(self):
        cache.clear()
        fresno = Region.objects.get(type='county', slug='fresno')
        assert next(p for p in views.find_area_places() if p['name'] == 'Fresno County')['url'] == fresno.get_emissions_url()
        assert next(p for p in views.find_area_places('emissions:region-dairies') if p['name'] == 'Fresno County')['url'] == fresno.get_emissions_dairies_url()


class LookupMixinTests(TestCase):
    """The region and point lookups the emissions and dairy pages share."""
    fixtures = ['regions.yaml', 'emissions.yaml']

    def setUp(self):
        cache.clear()
        self.fresno = Region.objects.get(type=Region.Type.COUNTY, slug='fresno')

    def test_get_page_region(self):
        assert views.get_page_region(self.fresno.sqid) == self.fresno
        retired = make(Region.Type.TRACT, '06019000199', AROUND_PLANT, version='2010')
        assert views.get_page_region(retired.sqid) is None
        assert views.get_page_region('nope') is None

    def test_region_redirect_uses_its_url_method(self):
        class DairyRedirect(views.RegionRedirect):
            url_method = 'get_emissions_url'
        request = RequestFactory().get('/x/', {'year': '2023'})
        response = DairyRedirect.as_view()(request, sqid=self.fresno.sqid)
        assert response.status_code == 301
        assert response['Location'] == f'{self.fresno.get_emissions_url()}?year=2023'

    def test_near_lookup(self):
        mixin = views.NearLookupMixin()
        request = RequestFactory().get('/x/', {'lat': '36.737', 'lng': '-119.787', 'radius': '3', 'label': 'x' * 500})
        mixin.request = request
        assert mixin.lookup_near(request) is None
        assert mixin.county == self.fresno and mixin.near.radius == 3
        assert len(request.GET['label']) == views.MAX_LABEL
        assert mixin.near_params() == {'lat': '36.7370', 'lng': '-119.7870', 'radius': 3, 'label': 'x' * views.MAX_LABEL}
        assert mixin.near_title().startswith('Within 3 miles of xxx')
        assert [option['miles'] for option in mixin.radius_options()] == [1, 3, 5]
        bounced = views.NearLookupMixin()
        response = bounced.lookup_near(RequestFactory().get('/x/', {'lat': '47.6', 'lng': '-122.3'}))
        assert response.status_code == 302 and response['Location'].endswith('?find=1')


class FacilityAreaLineTests(TestCase):
    fixtures = ['regions.yaml', 'emissions.yaml']

    def setUp(self):
        cache.clear()

    def test_area_links_from_the_point_beside_the_reported_address(self):
        from camp.apps.emissions.models import Facility

        plant = Facility.objects.get(name='TEST PLANT')
        tract = make(Region.Type.TRACT, '06019000100', AROUND_PLANT)
        tract.metadata = {**tract.metadata, 'namelsad': 'Census Tract 1'}
        tract.save(update_fields=['metadata'])
        content = self.client.get(plant.get_absolute_url()).content.decode()
        # The address as the state reported it, ZIP included...
        assert '93728' in content
        # ...and the areas the facility counts in, from its point.
        assert f'href="{plant.county.get_emissions_url()}' in content
        assert f'href="{tract.get_emissions_url()}' in content and 'Census Tract 1' in content

    def test_no_point_links_the_county_only(self):
        from camp.apps.emissions.models import Facility

        cement = Facility.objects.get(name='TEST CEMENT')
        cement.point = None
        cement.save(update_fields=['point'])
        links = views.area_links([cement.county])
        assert [link['url'] for link in links] == [cement.county.get_emissions_url()]


class PesticidesLinkTests(TestCase):
    """The tab row's right-aligned link to the same place in the pesticides explorer."""
    fixtures = ['regions.yaml', 'emissions.yaml']

    def test_region_tabs_link_their_pesticides_page(self):
        fresno = Region.objects.get(type=Region.Type.COUNTY, slug='fresno')
        content = self.client.get(fresno.get_emissions_url()).content.decode()
        assert f'area-cross-link" href="{fresno.get_pesticides_url()}"' in content
        # A tab with no pesticides counterpart opens its Overview.
        content = self.client.get(fresno.get_emissions_tab_url('facilities')).content.decode()
        assert f'area-cross-link" href="{fresno.get_pesticides_url()}"' in content

    def test_a_tract_has_none(self):
        tract = make(Region.Type.TRACT, 'T1', AROUND_PLANT)
        assert 'area-cross-link' not in self.client.get(tract.get_emissions_url()).content.decode()

    def test_near_me_keeps_the_point(self):
        content = self.client.get(reverse('emissions:near-me'), {'lat': '36.737', 'lng': '-119.787', 'radius': '3', 'label': 'Home'}).content.decode()
        assert f'href="{reverse("pesticides:near-me")}?lat=36.7370&amp;lng=-119.7870&amp;radius=3&amp;label=Home"' in content
