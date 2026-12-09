import calendar
import csv
import hashlib
import math
import random
from datetime import date, timedelta
from types import SimpleNamespace
from urllib.parse import urlencode

from django.conf import settings
from django.contrib.gis.geos import Point
from django.contrib.gis.measure import D
from django.core.cache import cache
from django.core.paginator import Paginator
from django.db.models import Case, CharField, Count, F, FloatField, IntegerField, Min, OuterRef, Prefetch, Q, Subquery, Sum, Value, When
from django.db.models.functions import Coalesce, Concat, Lower, TruncMonth
from django.http import Http404, HttpResponse
from django.shortcuts import redirect
from django.urls import reverse
from django.utils import timezone
from django.utils.functional import cached_property
from django.views.generic import RedirectView

import vanilla

from camp.api.v2.pesticides.sections import radius_bbox
from camp.apps.pesticides import maps, notes, places, stats
from camp.apps.pesticides.links import CHEMICAL_PAGE, SECTION_NOTICES, SECTION_PAGE, SECTION_RECORDS, page_url_pattern
from camp.apps.pesticides.forms import (
    ChemicalFilterForm, CommodityFilterForm, NO_METHOD, NoticeFilterForm, ProductFilterForm, RecordsFilterForm,
)
from camp.apps.pesticides.models import (
    Chemical, Commodity, FumigationMethod, PesticideNotice, PesticideUse, PesticideUseRollup, PesticideUseTotal,
    Product, ProductChemical,
)
from camp.apps.regions.models import Location, Region
from camp.apps.regions import headers, shapes
from camp.utils import mapconfig
from camp.utils import mapfigure

# Sentinel for "sqid didn't resolve to an object" in ExplorerListMixin.related.
# Not Http404 -- that's an exception class, not a value, and using it as a
# dict value / membership check reads as if it might be raised.
MISSING = object()

def county_options():
    """(slug, name) for the county scope picker, in name order."""
    return list(Region.objects.filter(type=Region.Type.COUNTY).order_by('name').values_list('slug', 'name'))


def year_context(year, all_years=False, county=None, county_scope=True, concern=False,
        concern_scope=True):
    """
    Context every explorer page needs for the scope controls (year, county,
    and the chemicals-of-concern toggle) and the scope-pinned links.
    `county_scope=False` hides the county picker on pages that are already
    narrower than a county (a place, a section); the county still rides
    along in their links. `concern_scope=False` hides the chemicals-of-concern
    toggle on a page it can't narrow (the About page), the way an empty
    `year_options` hides the year picker.
    """
    return {
        'year': year,
        'all_years': all_years,
        # '2023' or '2014-2023' -- what headings say instead of the raw year,
        # and the flag templates test for "is a year in play at all".
        'year_label': stats.year_label(year, all_years),
        'latest_year': stats.latest_year(),
        'year_options': stats.available_years(),
        'county': county,
        'county_options': county_options() if county_scope else [],
        'concern': concern,
        'narrow_label': stats.narrow_label(concern),
        'narrow_choices': stats.NARROW_CHOICES,
        'narrow_options': [(value, label, stats.NARROW_HELP.get(value, '')) for value, label in stats.NARROW_CHOICES],
        'scope_concern': concern_scope,
        'scope_qs': stats.scope_query(year, all_years, county, concern),
    }


def scope_county(request):
    """The county the explorer is scoped to (`?county=<slug>`), or None."""
    return resolve_county(request.GET.get('county'))


def scope_concern(request):
    """
    What the explorer is narrowed to: '' (all use) or one of stats.NARROW_VALUES.

    Still called `concern` everywhere downstream, where it's only ever tested
    for truth or passed along -- widening the value rather than threading a
    second flag is what keeps one control in the scope bar instead of two.
    """
    return stats.resolve_narrow(request.GET)



def movers_context(rows, year, all_years, field, lbs_field='lbs_chemical', key=()):
    """
    The "biggest movers" card's context, or None when there is nothing to
    compare against and the card should be left off the page.

    Always the loaded year before the scope year. Picking the pair is a map
    control (assets/js/pesticides/section-map.js), not an explorer-wide
    scope, so this card has no year of its own to be told -- which keeps it
    a fixed "what changed since last year" rather than a second thing to
    configure.

    `key` names what `rows` holds (the page's entity or place, county and
    narrowing), for caching: the two-year comparison reads both years' rows
    on every view otherwise.
    """
    if all_years or not year:
        return None
    year_from = stats.previous_year(year)
    if not year_from:
        return None
    # The same cap as the leaderboards beside it: ten rows of two numbers
    # each was the heaviest block on the page, for the least-read position.
    movers = stats.cached(
        stats.all_years_key('movers', *key, field, lbs_field, year_from, year),
        lambda: stats.top_movers(rows, year_from, year, field, lbs_field, limit=stats.RELATED_LIMIT),
    )
    if not movers['rising'] and not movers['falling']:
        return None
    return {
        **movers,
        'year_from': year_from,
        'year_to': year,
        # Paired for the template, which renders the two sides identically.
        'groups': [
            {'label': 'Rose most', 'rows': movers['rising'], 'empty': 'Nothing rose.'},
            {'label': 'Fell most', 'rows': movers['falling'], 'empty': 'Nothing fell.'},
        ],
    }


# Public pages link developers to the documentation, never to raw endpoints.
API_DOCS_URL = '/api/2.0/docs/#tag/pesticides'
CLIENT_DOCS_URL = 'https://sjvair.github.io/sjvair-python/client/resources/pesticides.html'


def lbs_subquery(field, year, lbs_field='lbs_chemical', county=None, all_years=False, related=None, concern=False):
    """
    Sum of pounds in `year` (or every loaded year) and `county`, when given,
    for the outer row, via `PesticideUseTotal.<field>`. With `related`
    ({'chemical': <Chemical>, ...}, a list's active entity filters) the sum
    is the pair's pounds from the rollup instead: a commodity list filtered
    to one chemical shows that chemical's pounds on each commodity, not the
    commodity's total. `concern` reads the rollup for the same reason -- a
    totals row names one entity, so its product and commodity rows carry no
    chemical to narrow to the chemicals of concern.
    """
    if related or concern:
        rows = PesticideUseRollup.objects.filter(**{field: OuterRef('pk')}, **(related or {}))
    else:
        rows = PesticideUseTotal.objects.filter(**{field: OuterRef('pk')})
    if concern:
        rows = stats.narrow_rows(rows, concern)
    if not all_years:
        rows = rows.filter(year=year)
    if county is not None:
        rows = rows.filter(county=county)
    return Subquery(
        rows
        .values(field)
        .annotate(total=Sum(lbs_field))
        .values('total'),
        output_field=FloatField(),
    )


def count_subquery(model, field, count_field):
    """Count of `model` (a model or a queryset) rows whose `field` points at the outer row, independent of outer joins."""
    rows = model if hasattr(model, 'filter') else model.objects.all()
    return Subquery(
        rows.filter(**{field: OuterRef('pk')})
        .values(field)
        .annotate(n=Count(count_field))
        .values('n'),
        output_field=IntegerField(),
    )


def related_pks(field, obj, target, year=None, county=None, all_years=False, concern=False):
    """
    PKs of `target` (a PesticideUseRollup FK name) that share a rollup row
    with obj, in `year` (or any loaded year) and `county` when given, so a
    list filtered to an entity is scoped the way its pounds column is.
    """
    rows = PesticideUseRollup.objects.filter(**{field: obj})
    if year and not all_years:
        rows = rows.filter(year=year)
    if county is not None:
        rows = rows.filter(county=county)
    if concern:
        rows = stats.narrow_rows(rows, concern)
    return rows.values(target)


def resolve_related(get, models):
    """
    Resolve `{param: obj}` from sqid query params for `models`
    ({param: Model or QuerySet}). A queryset constrains what the param may
    resolve to -- e.g. `section` only ever matches an MTRS region, so a
    county's sqid passed as `?section=` is MISSING rather than a silent
    mismatch. An unresolved sqid maps to MISSING rather than being silently
    ignored, so callers can turn that into an empty queryset instead of a 500
    or a filter that quietly matches everything.
    """
    related = {}
    for param, source in models.items():
        value = get.get(param)
        if value:
            queryset = source if hasattr(source, 'filter') else source.objects.all()
            related[param] = queryset.filter(sqid=value).first() or MISSING
    return related


def resolve_county(slug):
    if not slug:
        return None
    return Region.objects.filter(type=Region.Type.COUNTY, slug=slug).select_related('boundary').first()


def resolve_point_and_radius(data):
    """
    lat/lng come off a form's FloatFields, which already reject `nan`/`inf`
    strings during is_valid() -- that's what keeps GEOS from being handed a
    non-finite coordinate below. Range-check the parsed floats the same way
    the sections API does (camp/api/v2/pesticides/sections.py) so an
    out-of-range lat/lng (e.g. lat=200) is treated as "no point" rather than
    reaching Point(). An off-list radius is clamped to 1 mile.
    """
    lat, lng = data.get('lat'), data.get('lng')
    if lat is None or lng is None:
        return None, None
    if not (-90 <= lat <= 90 and -180 <= lng <= 180):
        return None, None
    try:
        radius = int(data.get('radius') or 1)
    except (TypeError, ValueError):
        radius = 1
    if radius not in places.RADIUS_CHOICES:
        radius = 1
    return Point(lng, lat, srid=4326), radius


def clear_url(request, *params):
    data = request.GET.copy()
    for param in params:
        data.pop(param, None)
    data.pop('page', None)
    encoded = data.urlencode()
    return f'{request.path}?{encoded}' if encoded else request.path


def paginated_count(kwargs):
    paginator = kwargs.get('paginator')
    return paginator.count if paginator else len(kwargs.get('object_list', []))


def centroid(region):
    """'lat,lng' of a region's boundary, as section_map_config wants it."""
    point = region.boundary.geometry.centroid
    return f'{point.y:.4f},{point.x:.4f}'


def resolve_map_center(*, section=None, region=None, point=None, radius=None, county=None):
    """(center, zoom, radius) for section_map_config, in priority order: an
    explicit section, then region, then point+radius, then county."""
    if section not in (None, MISSING) and section.boundary_id:
        return centroid(section), 13, None
    if region not in (None, MISSING) and region.boundary_id:
        return centroid(region), 10, None
    if point is not None:
        return f'{point.y:.4f},{point.x:.4f}', 12, radius
    if county is not None and county.boundary_id:
        return centroid(county), 9, None
    return None, None, None


def map_framed(*, section=None, region=None, point=None):
    """Whether the map frames something of its own (resolve_map_center's section, region or point), so a county filter's fit leaves it be."""
    return point is not None or any(
        target not in (None, MISSING) and target.boundary_id for target in (section, region)
    )


class NearestPageMixin:
    """
    A list's paging, the same on every browser: a junk or out-of-range
    `?page=` lands on the nearest real page (the first or the last) rather
    than a 404 -- a list shrinks under a bookmarked page as notices expire
    or a filter narrows it.
    """
    def paginate_queryset(self, queryset, page_size):
        paginator = self.get_paginator(queryset, page_size)
        try:
            number = int(self.request.GET.get(self.page_kwarg))
        except (TypeError, ValueError):
            number = 1
        # Django's get_page sends a number below 1 to the last page.
        return paginator.get_page(max(number, 1))


class ExplorerListMixin(NearestPageMixin):
    paginate_by = 50
    form_class = None
    section = None
    sort_fields = {}
    default_sort = 'name'
    related_models = {}
    # Names the search box suggests ("Try roundup"), one at random per page;
    # nothing once the reader is searching.
    search_examples = ()
    # The PesticideUseTotal/PesticideUseRollup FK that points at this list's model.
    rollup_field = None

    def dispatch(self, request, *args, **kwargs):
        self.year, self.all_years = stats.resolve_year_param(request.GET.get('year'))
        self.county = scope_county(request)
        self.concern = scope_concern(request)
        self.form = self.form_class(request.GET)
        self.form.is_valid()
        self.related = self.get_related_objects()
        return super().dispatch(request, *args, **kwargs)

    def apply_usage(self, queryset):
        """
        Keep only entities with reported use in the selected year -- or in any
        loaded year, with `?year=all` -- and county, when one is chosen, so the
        list matches its pounds column and the landing page's "used" counts
        rather than listing every registered name.
        """
        if not self.rollup_field or not (self.year or self.all_years):
            return queryset
        if self.concern:
            # Under a narrowing the totals table can't answer the question
            # (its product and commodity rows carry no chemical, and none
            # carries the method), so "used" comes off one cached group-by
            # over the narrowed rollup rather than a subquery per request.
            return queryset.filter(pk__in=list(stats.narrowed_keys(
                self.rollup_field, self.concern, self.year, self.all_years, self.county)))
        used = PesticideUseTotal.objects.all()
        if not self.all_years:
            used = used.filter(year=self.year)
        if self.county is not None:
            used = used.filter(county=self.county)
        return queryset.filter(pk__in=used.values(self.rollup_field))

    def narrowed_lbs(self, year, lbs_field):
        """
        The pounds column under a narrowing, as one cached group-by inlined
        as a CASE (the way CommodityList.chemical_count does), or None when
        the column needs the per-pair subquery instead: no narrowing, or an
        entity filter, where the column is the pair's pounds, not the
        entity's.
        """
        if not self.concern or self.related_filters():
            return None
        totals = stats.narrowed_lbs(self.rollup_field, lbs_field, self.concern, year, self.all_years, self.county)
        if not totals:
            return Value(None, output_field=FloatField())
        return Case(
            *[When(pk=pk, then=Value(lbs)) for pk, lbs in totals.items()],
            default=Value(None),
            output_field=FloatField(),
        )

    def lbs_annotation(self, year, lbs_field='lbs_chemical'):
        expr = self.narrowed_lbs(year, lbs_field)
        if expr is not None:
            return expr
        return lbs_subquery(
            self.rollup_field, year, lbs_field=lbs_field, county=self.county,
            all_years=self.all_years, related=self.related_filters(), concern=self.concern)

    def get_search_query(self):
        return (self.form.cleaned_data.get('q') or '').strip()

    def get_related_objects(self):
        return resolve_related(self.request.GET, self.related_models)

    def apply_related(self, queryset):
        for param, obj in self.related.items():
            if obj is MISSING:
                return queryset.none()
            queryset = self.filter_related(queryset, param, obj)
        return queryset

    def filter_related(self, queryset, param, obj):
        """Rows sharing a use record with `obj` in the list's year and county (see related_pks)."""
        return queryset.filter(pk__in=related_pks(
            param, obj, self.rollup_field, self.year, self.county, self.all_years, self.concern,
        ))

    def apply_filters(self, queryset, data):
        return queryset

    def annotate_queryset(self, queryset, year):
        return queryset

    def related_filters(self):
        """The list's resolved entity filters, as rollup lookups."""
        return {param: obj for param, obj in self.related.items() if obj is not MISSING}

    def get_sort(self):
        param = self.request.GET.get('sort') or ''
        key = param.lstrip('-')
        if key not in self.sort_fields:
            if self.get_search_query():
                return None, None, False
            param = self.default_sort
            key = param.lstrip('-')
        return param, self.sort_fields[key], param.startswith('-')

    def get_queryset(self):
        queryset = self.model.objects.all()
        query = self.get_search_query()
        if query:
            queryset = queryset.search(query)
        queryset = self.apply_related(queryset)
        queryset = self.apply_filters(queryset, self.form.cleaned_data)
        queryset = self.apply_usage(queryset)
        queryset = self.annotate_queryset(queryset, self.year)
        self.sort, field, desc = self.get_sort()
        if field:
            expr = F(field).desc(nulls_last=True) if desc else F(field).asc(nulls_last=True)
            queryset = queryset.order_by(expr, 'name', 'pk')
        return queryset

    def get_summary_sentence(self, count):
        noun = self.section if count != 1 else self.section[:-1]
        if self.section == 'commodities' and count == 1:
            noun = 'commodity'
        parts = [f'{count:,} {noun}']
        if self.concern:
            parts.append(f'narrowed to {stats.narrow_label(self.concern).lower()}')
        query = self.get_search_query()
        if query:
            parts.append(f'matching "{query}"')
        parts.extend(self.describe_filters(self.form.cleaned_data))
        where = f' in {self.county.name}' if self.county is not None else ''
        if self.all_years:
            parts.append(f'used{where} {stats.year_label(None, True)}')
        elif self.year:
            parts.append(f'used{where} in {self.year}')
        elif where:
            parts.append(f'used{where}')
        for param, obj in self.related.items():
            if obj is not MISSING:
                parts.append(f'linked to {obj.display_name}')
        return ' '.join(parts)

    def describe_filters(self, data):
        return []

    # Under an entity filter the pounds column is the pair's pounds (see
    # lbs_subquery), and the header says so: "Lbs of Sodium fluoroacetate",
    # "Lbs via Roundup Pro", "Lbs on Almond".
    LBS_LABEL_PREPOSITIONS = {'chemical': 'of', 'product': 'via', 'commodity': 'on'}

    def lbs_label(self):
        parts = ['Lbs']
        related = self.related_filters()
        for param in ('chemical', 'product', 'commodity'):
            if param in related:
                parts.append(f'{self.LBS_LABEL_PREPOSITIONS[param]} {related[param].display_name}')
        return ' '.join(parts) if len(parts) > 1 else 'Lbs applied'

    def get_context_data(self, **kwargs):
        count = paginated_count(kwargs)
        query = self.get_search_query()
        return super().get_context_data(
            form=self.form,
            query=query,
            search_example='' if query or not self.search_examples else random.choice(self.search_examples),
            sort=self.sort,
            result_count=count,
            **year_context(self.year, self.all_years, self.county, concern=self.concern),
            summary_sentence=self.get_summary_sentence(count),
            related={k: v for k, v in self.related.items() if v is not MISSING},
            lbs_label=self.lbs_label(),
            section=self.section,
            **kwargs,
        )


class ChemicalList(ExplorerListMixin, vanilla.ListView):
    model = Chemical
    form_class = ChemicalFilterForm
    search_examples = ('glyphosate', 'sulfur', 'chlorpyrifos', 'paraquat', 'malathion', 'copper', 'mineral oil', 'kaolin')
    template_name = 'pesticides/chemical-list.html'
    section = 'chemicals'
    sort_fields = {'name': 'sort_name', 'lbs': 'lbs_applied', 'products': 'product_count'}
    default_sort = '-lbs'
    related_models = {'product': Product, 'commodity': Commodity}
    rollup_field = 'chemical'

    def apply_filters(self, queryset, data):
        # The placeholders aren't chemicals; their pages stay reachable from
        # the records and product pages that cite them.
        queryset = queryset.exclude(chem_code__in=Chemical.PLACEHOLDER_CODES)
        if self.concern == stats.NARROW_CONCERN:
            queryset = queryset.filter(pk__in=stats.of_concern_chemicals())
        if data.get('category'):
            queryset = queryset.filter(categories__overlap=data['category'])
        if data.get('iarc_group'):
            queryset = queryset.filter(iarc_group=data['iarc_group'])
        return queryset

    def annotate_queryset(self, queryset, year):
        # "Sort by name" follows the shown name (Chemical.display_name): a
        # CDPR name with no letters sorts under its CompTox name; otherwise
        # CDPR's, case-insensitively, since the shown name differs only in case.
        queryset = queryset.annotate(
            product_count=Coalesce(count_subquery(ProductChemical, 'chemical', 'product'), 0),
            sort_name=Lower(Case(
                When(Q(name__regex=r'^[^A-Za-z]*$') & ~Q(preferred_name=''), then=F('preferred_name')),
                default=F('name'),
            )),
        )
        if year or self.all_years:
            queryset = queryset.annotate(
                lbs_applied=self.lbs_annotation(year)
            )
        else:
            queryset = queryset.annotate(lbs_applied=F('chem_code') * 0.0)
        return queryset

    def describe_filters(self, data):
        parts = []
        if data.get('category'):
            labels = dict(Chemical.Category.choices)
            parts.append('in ' + ' or '.join(str(labels[c]) for c in data['category']))
        if data.get('iarc_group'):
            parts.append(f'in IARC Group {data["iarc_group"]}')
        return parts


class ExplorerRedirect(vanilla.GenericView):
    model = None

    def get(self, request, sqid):
        obj = self.model.objects.filter(sqid=sqid).first()
        if obj is None:
            raise Http404
        # The map's popup links arrive here with the scope (`?year=`,
        # `?county=`); it carries over to the slugged URL.
        query = request.GET.urlencode()
        return redirect(obj.get_absolute_url() + (f'?{query}' if query else ''), permanent=True)


FIND_AREA_PLACES_CACHE_KEY = 'pesticides:find-area-places:v3'
FIND_AREA_PLACES_TTL = 60 * 60 * 24

# Short, human labels for the "Search by location" dropdown. Region.Type's own
# labels read a little long there ("ZIP Code"), and the dropdown shows the
# type as a trailing tag: "93725 · ZIP". Each community layer (city, urban
# area, CDP) is listed as-is, labeled: "Fresno · City", "Fresno · Urban area".
FIND_AREA_TYPE_LABELS = {
    Region.Type.COUNTY: 'County',
    **Region.COMMUNITY_LABELS,
    Region.Type.ZIPCODE: 'ZIP',
    Region.Type.SCHOOL_DISTRICT: 'School district',
    Region.Type.AB617_COMMUNITY: 'AB 617 community',
}


def find_area_place_list():
    """
    Every place we have a page for, as `{name, type, type_label, short_name,
    url}` sorted by name. Embedded in the landing page as JSON so the search
    box can match our own places in the browser, with no request per
    keystroke. Cached for a day -- regions change on import, not on traffic.
    """
    place_list = cache.get(FIND_AREA_PLACES_CACHE_KEY)
    if place_list is None:
        regions = (Region.objects
            .filter(type__in=places.PLACE_REGION_TYPES, boundary__isnull=False)
            .order_by('name')
            .values_list('sqid', 'slug', 'name', 'type')
        )
        place_list = [{
            'name': name,
            'type': region_type,
            'type_label': FIND_AREA_TYPE_LABELS.get(region_type, region_type),
            # "Fresno County" -> "Fresno" for the county links row.
            'short_name': name[:-len(' County')] if name.endswith(' County') else name,
            'url': reverse('pesticides:region', kwargs={'sqid': sqid, 'slug': slug}),
        } for sqid, slug, name, region_type in regions]
        cache.set(FIND_AREA_PLACES_CACHE_KEY, place_list, FIND_AREA_PLACES_TTL)
    return place_list


def find_field_context(tab, query=''):
    """
    The "Search by location" field at the head of a map tab's filter box
    (regions/includes/find-field.html, shared with the emissions explorer):
    a place, or a point, lands on the same `tab` of that place ('overview'
    for its page itself), carrying the scope `query` ('?year=2023' or '').
    """
    # A place's tab is its page's URL plus the tab (Region.get_pesticides_tab_url).
    suffix = '' if tab == 'overview' else f'{tab}/'
    place_list = [{**place, 'url': f"{place['url']}{suffix}"} for place in find_area_place_list()]
    return {
        'find_field': True,
        'find_area_places': place_list,
        'find_area_counties': [place for place in place_list if place['type'] == Region.Type.COUNTY],
        'find_area_ab617': [place for place in place_list if place['type'] == Region.Type.AB617_COMMUNITY],
        'find_area_qs': query,
        'find_near_url': reverse('pesticides:near-me' if tab == 'overview' else f'pesticides:near-me-{tab}'),
        'maptiler_key': settings.MAPTILER_API_KEY,
    }


class Home(vanilla.TemplateView):
    template_name = 'pesticides/home.html'

    def get_context_data(self, **kwargs):
        year, all_years = stats.resolve_year_param(self.request.GET.get('year'))
        county = scope_county(self.request)
        concern = scope_concern(self.request)
        data = stats.landing_stats(year, all_years, county, concern)
        county_rank = maps.county_metric(self.request.GET.get('rank'))
        movers_rows = PesticideUseRollup.objects.all()
        if county is not None:
            movers_rows = movers_rows.filter(county=county)
        if concern:
            movers_rows = stats.narrow_rows(movers_rows, concern)
        movers = movers_context(movers_rows, year, all_years, 'chemical',
            key=('valley', county.slug if county is not None else '', concern or ''))
        ramp = maps.ramp_for(self.request.GET.get('ramp'))
        by_county = maps.rank_counties(
            stats.with_rates(data['by_county'], year, all_years, concern), county_rank, ramp=ramp)
        county_map = maps.county_map(by_county, query=stats.scope_param(year, all_years, concern=concern), metric=county_rank, ramp=ramp) if by_county else None
        find_area_places = find_area_place_list()
        # The concern board's "View all" narrows the chemicals list the way
        # the board does, whatever the page's own scope is -- the same idea as
        # a place page's concern_records_url.
        concern_scope_qs = stats.scope_query(year, all_years, county, stats.NARROW_CONCERN)
        scope_qs = stats.scope_query(year, all_years, county, concern)
        # landing_stats carries `year`/`latest_year` too; year_context wins on overlap.
        return super().get_context_data(
            section=None,
            county_map=county_map,
            api_docs_url=API_DOCS_URL,
            client_docs_url=CLIENT_DOCS_URL,
            find_area_places=find_area_places,
            # Where each leaderboard's "View all" goes: its own list page,
            # carrying the page's scope.
            product_list_url=reverse('pesticides:product-list') + scope_qs,
            chemical_list_url=reverse('pesticides:chemical-list') + scope_qs,
            commodity_list_url=reverse('pesticides:commodity-list') + scope_qs,
            records_url=reverse('pesticides:records') + scope_qs,
            concern_chemical_list_url=reverse('pesticides:chemical-list') + concern_scope_qs,
            find_area_counties=[
                place for place in find_area_places
                if place['type'] == Region.Type.COUNTY
            ],
            find_area_ab617=[
                place for place in find_area_places
                if place['type'] == Region.Type.AB617_COMMUNITY
            ],
            maptiler_key=settings.MAPTILER_API_KEY,
            focus_find=self.request.GET.get('find') == '1',
            movers=movers,
            chemicals_board_title=stats.chemicals_title(concern, 'Most applied'),
            **{**data, 'by_county': by_county, **year_context(year, all_years, county, concern=concern)},
            county_rank=county_rank,
            county_metric_options=maps.county_metric_options(county_rank),
            county_metric_column=maps.county_metric_column(county_rank),
            **kwargs,
        )


class About(vanilla.TemplateView):
    template_name = 'pesticides/about.html'

    def get_context_data(self, **kwargs):
        # The page renders the scope bar, but nothing on it applies here:
        # take the scope context with the year picker dropped (as the notices
        # list does) and the concern toggle off, so the bar is breadcrumbs
        # only rather than controls that do nothing.
        scope = year_context(None, county_scope=False, concern_scope=False)
        scope.pop('year_options', None)
        return super().get_context_data(
            section='about',
            **scope,
            years=stats.years_loaded(),
            county_count=Region.objects.counties().count(),
            **kwargs,
        )


class ProductList(ExplorerListMixin, vanilla.ListView):
    model = Product
    form_class = ProductFilterForm
    search_examples = ('roundup', 'telone', 'lorsban', 'sevin', 'surround', 'gramoxone', 'kocide', 'dusting sulfur')
    template_name = 'pesticides/product-list.html'
    section = 'products'
    sort_fields = {'name': 'name', 'lbs': 'lbs_applied', 'chemicals': 'chemical_count', 'reg': 'reg_number'}
    default_sort = 'name'
    related_models = {'chemical': Chemical, 'commodity': Commodity}
    rollup_field = 'product'

    def get_queryset(self):
        queryset = super().get_queryset()
        if self.concern == stats.NARROW_CONCERN:
            # The table shows which of each product's ingredients are of
            # concern (in place of the flags), so fetch them with the page.
            queryset = queryset.prefetch_related(Prefetch(
                'product_chemicals',
                queryset=ProductChemical.objects.filter(chemical__in=stats.of_concern_chemicals()).select_related('chemical').order_by('-pct_active'),
                to_attr='concern_ingredients',
            ))
        return queryset

    def apply_filters(self, queryset, data):
        if self.concern == stats.NARROW_CONCERN:
            # A product is "of concern" when one of its active ingredients is.
            queryset = queryset.filter(pk__in=ProductChemical.objects
                .filter(chemical__in=stats.of_concern_chemicals())
                .values('product'))
        fumigant = self.form.bool_value('fumigant')
        if fumigant is not None:
            queryset = queryset.filter(is_fumigant=fumigant)
        # CDPR's per-product flag, with the ingredient rule for products its
        # file doesn't list (see ProductQuerySet.restricted_expression).
        restricted = self.form.bool_value('california_restricted')
        if restricted is not None:
            queryset = queryset.restricted(restricted)
        return queryset

    def annotate_queryset(self, queryset, year):
        queryset = queryset.annotate(
            chemical_count=Coalesce(count_subquery(ProductChemical.objects.exclude(chemical__chem_code__in=Chemical.PLACEHOLDER_CODES), 'product', 'chemical'), 0)
        )
        if year or self.all_years:
            queryset = queryset.annotate(
                lbs_applied=self.lbs_annotation(year, stats.product_lbs_field('chemical' in self.related_filters()))
            )
        else:
            queryset = queryset.annotate(lbs_applied=F('prodno') * 0.0)
        return queryset

    def describe_filters(self, data):
        parts = []
        if self.form.bool_value('fumigant') is True:
            parts.append('that are fumigants')
        if self.form.bool_value('fumigant') is False:
            parts.append('that are not fumigants')
        if self.form.bool_value('california_restricted') is True:
            parts.append('restricted in California')
        if self.form.bool_value('california_restricted') is False:
            parts.append('not restricted in California')
        return parts


class CommodityList(ExplorerListMixin, vanilla.ListView):
    model = Commodity
    rollup_field = 'commodity'
    form_class = CommodityFilterForm
    search_examples = ('almond', 'grape', 'pistachio', 'cotton', 'tomato', 'orange', 'alfalfa', 'strawberry')
    template_name = 'pesticides/commodity-list.html'
    section = 'commodities'
    sort_fields = {'name': 'name', 'lbs': 'lbs_applied', 'chemicals': 'chemical_count', 'site': 'site_code'}
    default_sort = '-lbs'
    related_models = {'chemical': Chemical, 'product': Product}

    def annotate_queryset(self, queryset, year):
        if not year and not self.all_years:
            return queryset.annotate(lbs_applied=F('pk') * 0.0, chemical_count=F('pk') * 0)
        return queryset.annotate(
            lbs_applied=self.lbs_applied(year),
            chemical_count=self.chemical_count(year),
        )

    def lbs_applied(self, year):
        """
        The pounds column. Normally the per-commodity totals subquery; under a
        narrowing that has to read the rollup (a totals row's commodity rows
        carry no chemical, or method), and the correlated sum then runs once
        per commodity on the page -- seconds, across all years. So the
        narrowed pounds come from one cached group-by instead (see
        ExplorerListMixin.narrowed_lbs). An entity filter still goes through
        the subquery: then the column is the pair's pounds, not the
        commodity's.
        """
        return self.lbs_annotation(year)

    def chemical_count(self, year):
        """
        Distinct chemicals applied to each commodity, still sortable in SQL:
        one cached group-by (for the year, or every year), inlined as a CASE
        over the ~250 commodities that have any use at all. A correlated
        count per commodity was the list's whole cost.
        """
        counts = stats.commodity_chemical_counts(
            self.county, self.concern, year=None if self.all_years else year)
        if not counts:
            return Value(0, output_field=IntegerField())
        return Case(
            *[When(pk=pk, then=Value(n)) for pk, n in counts.items()],
            default=Value(0),
            output_field=IntegerField(),
        )


class ExplorerDetailMixin:
    lookup_field = 'sqid'
    lookup_url_kwarg = 'sqid'
    section = None
    lbs_field = 'lbs_chemical'
    use_field = None          # PesticideUse FK name for this entity
    # Whether pounds per acre-treatment means anything here. It's the acreage
    # each application covered, so summing it across the chemicals on one
    # field counts that ground once per chemical: sound for a product, near
    # enough for a chemical, and badly inflated for a commodity, where every
    # chemical used on the crop piles onto the same orchards.
    shows_lbs_per_acre = True
    api_param = None          # v2 API query param name, shown as a hint for developers
    has_notices = True
    # Set from the request in get_context_data; declared here so
    # get_rollup() is safe to call from anywhere.
    concern = False
    concern_excluded = False
    concern_active = ''

    @property
    def chemical_scoped(self):
        """Whether every row on this page is one chemical's, so per-row measures are right."""
        return self.use_field == 'chemical'

    @property
    def apps_field(self):
        return stats.apps_field_for(self.chemical_scoped)

    def get_rollup(self):
        rows = PesticideUseRollup.objects.filter(**{self.use_field: self.object})
        if self.county is not None:
            rows = rows.filter(county=self.county)
        if self.concern_active:
            rows = stats.narrow_rows(rows, self.concern_active)
        return rows

    def shows_fume_methods(self):
        """Whether this page breaks field fumigation down by technique: fumigants only."""
        return False

    def get_fume_uses(self):
        """
        The raw field-fumigation records in this page's scope (entity, county,
        narrowing). The technique code lives on the records, not the rollup.
        """
        uses = PesticideUse.objects.filter(**{self.use_field: self.object}, aerial_ground='F')
        if self.county is not None:
            uses = uses.filter(county=self.county)
        if self.concern_active:
            uses = stats.narrow_rows(uses, self.concern_active, method_field='aerial_ground')
        return uses

    def by_fume_method(self, year, all_years):
        if not self.shows_fume_methods():
            return []
        return self.cached_stat('by_fume_method', lambda: stats.by_fume_method(
            stats.in_year(self.get_fume_uses(), year, all_years),
            'lbs_product' if self.lbs_field == 'lbs_product_once' else self.lbs_field,
            chemical_scoped=self.chemical_scoped, once=self.lbs_field == 'lbs_product_once'))

    def concern_applies(self):
        """
        Does the chemicals-of-concern scope narrow this page, or exclude the
        page's own subject? A product or commodity page narrows to its
        concern-chemical rows; a chemical page that isn't of concern would be
        left blank, so it renders unscoped with a note instead.
        """
        return True

    def get_notices(self):
        return PesticideNotice.objects.none()

    def get_notes(self):
        return []

    def api_value(self):
        raise NotImplementedError

    def get_related(self):
        """Return (related_a, related_b) dicts. Each: {title, kind, rows, show_all_url}."""
        raise NotImplementedError

    def cached_stat(self, name, build, always=False):
        """
        An all-years aggregate reads every loaded year of this entity's rollup
        rows -- hundreds of thousands for a widely-used chemical, and seconds
        per page -- and even one year of a crop like almonds takes most of a
        second. They only change on import, so cache them all, per year.

        `always` for the aggregates that read every year whatever the scope --
        the seasonality grid -- so one entry serves every year's page.
        """
        scope = self.county.slug if self.county is not None else ''
        if self.concern_active:
            scope = f'{scope}:{self.concern_active}'
        period = stats.ALL_YEARS if always else (stats.year_param(self.year, self.all_years) or 'none')
        return stats.cached(stats.all_years_key('detail', self.use_field, self.object.pk, scope, period, name), build)

    def top_related(self, field, lbs_field=None, limit=stats.RELATED_LIMIT):
        lbs_field = lbs_field or self.lbs_field
        return self.cached_stat(f'top:{field}:{lbs_field}:{limit}', lambda: stats.top_related(
            self.get_rollup(), self.year, field, lbs_field, limit, all_years=self.all_years,
        ))

    def related_card(self, title, kind, rows, list_url_name, param, show_pct=False, show_lbs=True,
            complete=None, compact=False, limit=stats.RELATED_LIMIT):
        """
        show_pct: rows carry pct_active (only product<->chemical relations do).
        show_lbs: rows carry pounds (a product's ingredient list does not).
        complete: every related object is already listed, so no "Show all".
            Worked out from the row count against `limit` unless given: a
            list shorter than the cap is the whole list, and offering to
            show all of one row links to what's already on screen.
        compact: the list is short by nature rather than by chance -- three
            products in five have a single active ingredient and four in five
            have at most two -- so the card takes the narrow column and sizes
            to its rows instead of stretching to match a top-ten beside it.
        """
        if complete is None:
            complete = len(rows) < limit
        scope = stats.scope_param(self.year, self.all_years, self.county, self.concern)
        return {
            'title': title,
            'kind': kind,
            'rows': rows,
            'show_pct': show_pct,
            'show_lbs': show_lbs and not self.hide_lbs(),
            'complete': complete,
            'compact': compact,
            'show_all_url': reverse(list_url_name) + f'?{param}={self.object.sqid}' + (
                f'&{scope}' if scope else ''
            ),
        }

    def hide_lbs(self):
        """No pounds on a placeholder chemical's page: CDPR reports none for it."""
        return getattr(self.object, 'is_placeholder', False)

    def get_summary_sentence(self, totals, label, top, verb='on'):
        if not totals['applications'] or not label:
            return ''
        if self.county is not None:
            sentence = f'Applied in {self.county.name} in {label}'
        else:
            sentence = f'Applied in {totals["counties"]} of {stats.SJV_COUNTY_COUNT} SJV counties in {label}'
        # "Mostly on X" ranks by pounds, which a placeholder doesn't have.
        names = [] if self.hide_lbs() else [r.obj.display_name for r in top[:2]]
        if names:
            joined = ' and '.join(names)
            sentence += f', mostly {verb} {joined}' if verb else f', mostly {joined}'
        return sentence + '.'

    def get_context_data(self, **kwargs):
        year, all_years = stats.resolve_year_param(self.request.GET.get('year'))
        self.year, self.all_years = year, all_years
        self.county = scope_county(self.request)
        # The toggle stays on in the links and the scope bar even where it
        # can't narrow this page; `concern_excluded` is what says so.
        self.concern = scope_concern(self.request)
        self.concern_excluded = bool(self.concern) and not self.concern_applies()
        # The narrowing's value, not just whether one is on: `x and not y`
        # would collapse 'concern' to True and stop narrow_rows() telling
        # the two narrowings apart.
        self.concern_active = '' if self.concern_excluded else self.concern
        rows = self.get_rollup()
        notices = self.get_notices()
        scope = stats.scope_param(year, all_years, self.county, self.concern)
        totals = self.cached_stat('totals', lambda: stats.year_totals(rows, year, self.lbs_field, all_years=all_years, apps_field=self.apps_field))
        if not self.shows_lbs_per_acre:
            totals = {**totals, 'lbs_per_acre': None}
        related_a, related_b = self.get_related()
        upcoming_days = stats.upcoming_by_day(notices) if self.has_notices else []
        context = super().get_context_data(
            section=self.section,
            years=stats.years_loaded(),
            **year_context(year, all_years, self.county, concern=self.concern),
            county_total=stats.SJV_COUNTY_COUNT,
            concern_excluded=self.concern_excluded,
            totals=totals,
            by_year=self.cached_stat('by_year', lambda: stats.by_year(rows, self.lbs_field, self.apps_field), always=True),
            by_county=self.cached_stat('by_county', lambda: stats.by_county(rows, year, self.lbs_field, all_years=all_years, apps_field=self.apps_field)),
            by_method=self.cached_stat('by_method', lambda: stats.by_method(rows, year, self.lbs_field, all_years=all_years, apps_field=self.apps_field)),
            by_fume_method=self.by_fume_method(year, all_years),
            by_month=self.cached_stat('by_month', lambda: stats.by_month(rows, year, self.lbs_field, all_years=all_years, apps_field=self.apps_field)) if (year or all_years) else [],
            # Always every year: seasonality only reads as a shift across them.
            by_year_month=self.cached_stat(
                'by_year_month', lambda: stats.by_year_month(rows, self.lbs_field, self.apps_field), always=True),
            related_a=related_a,
            related_b=related_b,
            records_url=reverse('pesticides:records') + f'?{self.use_field}={self.object.sqid}' + (
                f'&{scope}' if scope else ''
            ),
            has_notices=self.has_notices,
            notices_url=(
                reverse('pesticides:notice-list') + f'?{self.use_field}={self.object.sqid}'
                + (f'&county={self.county.slug}' if self.county is not None else '')
                + (f'&{stats.NARROW_PARAM}={self.concern}' if self.concern else '')
            ) if self.has_notices else '',
            upcoming=stats.notices_in_days(upcoming_days),
            upcoming_days=upcoming_days,
            upcoming_by_county=stats.upcoming_by_county(notices) if self.has_notices else [],
            upcoming_count=stats.upcoming_count(notices) if self.has_notices else 0,
            notice_window=stats.notice_window(),
            api_docs_url=API_DOCS_URL,
            client_docs_url=CLIENT_DOCS_URL,
            api_filter=f'{self.api_param}={self.api_value()}',
            notes=notes.notes_for(self.get_notes()),
            hide_lbs=self.hide_lbs(),
            **kwargs,
        )
        context['summary_sentence'] = self.get_summary_sentence(totals, context['year_label'], self.summary_top(context))
        # The section map, filtered to this entity, shows where it's applied;
        # the county choropleth stays as the map's noscript fallback.
        context['map_config'] = section_map_config(
            year, all_years=all_years, show_notices=False,
            county=self.county.slug if self.county is not None else None,
            concern=self.concern_active,
            **{self.use_field: self.object},
        )
        context['full_map_url'] = reverse('pesticides:map') + f'?{self.use_field}={self.object.sqid}' + (
            f'&{scope}' if scope else ''
        )
        county_rank = maps.county_metric(self.request.GET.get('rank'), hide_lbs=self.hide_lbs())
        ramp = maps.ramp_for(self.request.GET.get('ramp'))
        # The axis flips on an entity page: which counties moved for this one.
        context['movers'] = movers_context(rows, year, all_years, 'county', self.lbs_field, key=(
            'detail', self.use_field, self.object.pk, self.county.slug if self.county is not None else '', self.concern_active))
        context['by_county'] = maps.rank_counties(
            stats.with_rates(context['by_county'], year, all_years, self.concern), county_rank, ramp=ramp)
        context['county_rank'] = county_rank
        context['county_metric_options'] = maps.county_metric_options(county_rank, hide_lbs=self.hide_lbs())
        context['county_metric_column'] = maps.county_metric_column(county_rank, hide_lbs=self.hide_lbs())
        context['county_map'] = maps.county_map(context['by_county'], query=stats.scope_param(year, all_years, concern=self.concern), metric=county_rank, ramp=ramp) if context['by_county'] else None
        return context

    def summary_top(self, context):
        return context['related_b']['rows']


def with_pct_active(rows, pct_by_pk):
    for row in rows:
        row.pct_active = pct_by_pk.get(row.obj.pk)
    return rows


class ChemicalDetail(ExplorerDetailMixin, vanilla.DetailView):
    model = Chemical
    template_name = 'pesticides/chemical-detail.html'
    section = 'chemicals'
    use_field = 'chemical'
    api_param = 'chemical'

    def api_value(self):
        return self.object.chem_code

    def get_notices(self):
        return PesticideNotice.objects.filter(chemicals=self.object)

    def shows_fume_methods(self):
        return Chemical.Category.FUMIGANT in (self.object.categories or [])

    def concern_applies(self):
        if self.concern == stats.NARROW_CONCERN:
            return self.object.is_of_concern
        if self.concern == stats.NARROW_RESTRICTED:
            # Restricted is a property of the product (CDPR's flag), so the
            # chemical applies when a restricted product containing it was
            # reported in scope, whether or not the chemical is on our list.
            rows = PesticideUseRollup.objects.filter(chemical=self.object)
            if self.county is not None:
                rows = rows.filter(county=self.county)
            return stats.in_year(stats.narrow_rows(rows, self.concern), self.year, self.all_years).exists()
        return True

    def get_notes(self):
        return notes.keys_for_chemical(self.object)

    def get_related(self):
        pct = dict(self.object.product_chemicals.values_list('product_id', 'pct_active'))
        products = with_pct_active(self.top_related('product'), pct)
        commodities = self.top_related('commodity')
        return (
            self.related_card('Products containing this chemical', 'products', products, 'pesticides:product-list', 'chemical', show_pct=True),
            self.related_card('Applied to', 'commodities', commodities, 'pesticides:commodity-list', 'chemical'),
        )


class ProductDetail(ExplorerDetailMixin, vanilla.DetailView):
    model = Product
    template_name = 'pesticides/product-detail.html'
    section = 'products'
    use_field = 'product'
    lbs_field = 'lbs_product_once'
    api_param = 'product'

    def get_queryset(self):
        return Product.objects.prefetch_related('chemicals')

    def api_value(self):
        return self.object.prodno

    def get_notices(self):
        return PesticideNotice.objects.filter(products=self.object)

    def shows_fume_methods(self):
        return self.object.is_fumigant

    def concern_applies(self):
        # A product whose active ingredients are all off the lists has no
        # concern pounds at all, so scoping it would blank the page; it
        # renders unscoped with a note instead, like a chemical that isn't
        # of concern.
        if self.concern == stats.NARROW_RESTRICTED:
            # Restricted is a property of the product (CDPR's flag, else the
            # ingredient rule), not of any one chemical.
            return self.object.is_restricted
        if self.concern == stats.NARROW_CONCERN:
            chemicals = stats.of_concern_chemicals()
        else:
            return True
        return ProductChemical.objects.filter(product=self.object, chemical__in=chemicals).exists()

    def get_notes(self):
        return notes.keys_for_product(self.object)

    def get_related(self):
        pct = dict(self.object.product_chemicals.values_list('chemical_id', 'pct_active'))
        # Active ingredients are a property of the product, not of use records,
        # so list all of them (ranked by pct_active) rather than by pounds.
        # Always the full list, even under the chemicals-of-concern scope:
        # what a product is made of is a registration fact, not something
        # the scope should hide.
        ingredients = self.object.chemicals.all()
        chemicals = [
            SimpleNamespace(obj=c, lbs=None, pct_active=pct.get(c.pk))
            for c in sorted(ingredients, key=lambda c: -(pct.get(c.pk) or 0))
        ]
        commodities = self.top_related('commodity')
        return (
            self.related_card('Active ingredients', 'chemicals', chemicals, 'pesticides:chemical-list', 'product', show_pct=True, show_lbs=False, complete=True, compact=True),
            self.related_card('Applied to', 'commodities', commodities, 'pesticides:commodity-list', 'product'),
        )


class CommodityDetail(ExplorerDetailMixin, vanilla.DetailView):
    model = Commodity
    template_name = 'pesticides/commodity-detail.html'
    section = 'commodities'
    use_field = 'commodity'
    shows_lbs_per_acre = False
    api_param = 'commodity'
    has_notices = False

    def api_value(self):
        return self.object.site_code

    def concern_applies(self):
        # Nothing of concern reported on this commodity in the year and
        # county on screen: the scoped page would be all zeros, so it
        # renders unscoped with a note (see ProductDetail.concern_applies).
        if self.concern not in {stats.NARROW_CONCERN, stats.NARROW_RESTRICTED}:
            # Fumigant and aerial narrowings can't exclude a commodity; a
            # commodity they leave empty shows the normal empty states.
            return True
        rows = PesticideUseRollup.objects.filter(commodity=self.object)
        if self.county is not None:
            rows = rows.filter(county=self.county)
        return stats.in_year(stats.narrow_rows(rows, self.concern), self.year, self.all_years).exists()

    def get_related(self):
        return (
            self.related_card('Chemicals applied', 'chemicals', self.top_related('chemical'), 'pesticides:chemical-list', 'commodity'),
            self.related_card('Products applied', 'products', self.top_related('product', 'lbs_product_once'), 'pesticides:product-list', 'commodity'),
        )

    def summary_top(self, context):
        return context['related_a']['rows']

    def get_summary_sentence(self, totals, label, top, verb='with'):
        # "Applied ..., mostly with Mineral oil and Glyphosate": the chemicals
        # applied to this commodity, not what it was applied on.
        return super().get_summary_sentence(totals, label, top, verb='with')


SJV_CENTER = '36.75,-119.80'
SJV_ZOOM = 8


# MapTiler's neutral gray "dataviz" vector style, as on the map figures
# (camp.utils.mapfigure): a quiet ground for the choropleth.
MAP_STYLE = mapfigure.MAP_STYLE


def clip_url(sqid, buffer=0):
    """The regions API's GeoJSON for a region widened by `buffer` miles."""
    url = f'/api/2.0/regions/{sqid}/'
    return f'{url}?buffer={buffer}' if buffer else url


def section_map_config(year, *, center=None, zoom=None, radius=None, chemical=None, product=None, commodity=None, county=None, highlight=None, outline_url=None, all_years=False, show_notices=True, show_locations=False, concern=False, toolbar=False, compare=None, show_all_sections=False, locations_area=None, notices_url=None, section_notices_extra=None, clip_region=None, buffer=0, method=None, notice_method=None, location_ids=None, place=None, framed=False):
    year = year or stats.latest_year()
    scope = stats.scope_param(year, all_years, county, concern)
    # A list page's own table filters, carried on the endpoint URLs so every
    # request the map makes from them (the grid, the lens, "all sections",
    # the notices) is narrowed the way the table beside it is: the records'
    # application method, the notice list's method.
    sections_fixed = bool(clip_region or county or place not in (None, MISSING))
    grid_query = f"?{urlencode({'method': method})}" if method else ''
    past_notices = bool(notices_url)
    notices_url = notices_url or '/api/2.0/pesticides/notices/active/'
    if notice_method:
        notices_url += ('&' if '?' in notices_url else '?') + urlencode({'method': notice_method})
    scope_suffix = f'&{scope}' if scope else ''
    config = {
        # Upcoming-notice markers start on where notices are the subject of
        # the page, off where the reader came for the use data (records, and
        # the entity pages). Either way the map's own checkbox flips it.
        'show_notices': '1' if show_notices else '0',
        # School and child care markers: on where the schools are the
        # subject of the page (a school district), off everywhere else.
        'show_locations': '1' if show_locations else '0',
        # "All sections" at the township zoom: always on a map scoped to a
        # place -- a region's tabs, a county, or a list narrowed to a region
        # (`place`) -- which is small enough to draw every section, so only
        # the valley-wide maps group them into townships; and where the page
        # is about individual sites (a near-me Schools tab). A scoped map has
        # no toggle for it (`sections_fixed`).
        'show_all_sections': '1' if show_all_sections or sections_fixed else '0',
        'sections_fixed': '1' if sections_fixed else '0',
        # The schools to show, as the locations endpoint's area parameters
        # (region=, or lat/lng/radius): all of a place's, at any zoom, in
        # place of whatever's in view.
        'locations_area': urlencode(locations_area) if locations_area else '',
        # The Schools tab's filters (name, type, district, run by), as the
        # sites they leave: the map draws only these. Worked out by the
        # table's own filter (places.schools_panel), so the two can't disagree.
        'locations_filtered': '1' if location_ids is not None else '0',
        'location_ids': ','.join(location_ids or ()),
        'sections_url': '/api/2.0/pesticides/sections/' + grid_query,
        # The covered counties' outlines, from the regions API.
        'counties_url': f"{reverse('api:v2:regions:region-geojson')}?type=county",
        'townships_url': '/api/2.0/pesticides/townships/' + grid_query,
        # The notices layer: the active endpoint, or (notices_url given) the
        # archive's, which the legend and popups word as "past".
        'notices_url': notices_url,
        'notices_past': '1' if past_notices else '0',
        'locations_url': '/api/2.0/pesticides/locations/',
        'section_url_pattern': '/api/2.0/pesticides/sections/{id}/',
        'section_page_url': SECTION_PAGE(),
        # Where a section's popup goes besides its own page: the records
        # browser and the notices list, each narrowed to that section and
        # carrying the page's scope. Built here rather than in the JS so
        # there's one place that decides what the scope looks like.
        'section_records_url': SECTION_RECORDS() + scope_suffix,
        # (In past mode the list link carries the mode and month along.)
        'section_notices_url': SECTION_NOTICES() + scope_suffix + (f'&{section_notices_extra}' if section_notices_extra else ''),
        # The bare-sqid redirect: it 301s to the slugged detail URL, so the
        # JS doesn't need the slug.
        'chemical_page_url': CHEMICAL_PAGE(),
        'product_page_url': page_url_pattern('pesticides:product-redirect'),
        'notice_page_url': page_url_pattern('pesticides:notice-detail'),
        # The MapTiler SDK map (section-map.js) takes the key and a style id
        # straight off the container.
        'maptiler_key': settings.MAPTILER_API_KEY,
        'style': MAP_STYLE,
        # What the grid endpoints are asked for ("all" sums every loaded
        # year) and how the popups say it ("in 2023" / "across 2014–2023").
        'year': stats.ALL_YEARS if all_years else (year or ''),
        'year_label': stats.year_label(year, all_years),
        'center': center or SJV_CENTER,
        'zoom': zoom or SJV_ZOOM,
        # With nothing else framing the map (a place's radius or outline, a
        # highlighted section, an explicit center), it opens fitted to the
        # county outlines once they load, so the whole valley is in view at
        # any aspect ratio; the fixed center/zoom only covers the wait.
        'fit': '' if any((center, zoom, radius, highlight, outline_url)) else 'valley',
        # The page frames a section, place or point: a county filter's fit
        # (section-map.js fitCounty) mustn't zoom out over it.
        'framed': '1' if framed else '0',
        'radius': radius or '',
        'chemical': str(chemical.chem_code) if chemical else '',
        'product': str(product.prodno) if product else '',
        'commodity': commodity.site_code if commodity else '',
        # A clipped map is bounded by its region's shape, not a county: the
        # county filter would cut the widened shape off at the county line.
        'county': '' if clip_region else (county or ''),
        # The narrowing's value, passed straight through to the grid
        # endpoints as `narrow=<value>`.
        'narrow': concern or '',
        # The year the map shades the change against. A control on the main
        # map's toolbar, not explorer scope: it stays out of scope_param, so
        # no other page offers it or carries it in a link.
        'compare': str(compare) if compare else '',
        'highlight': highlight or '',
        # A regions-API URL whose boundary the map draws and fits to (place pages).
        'outline_url': outline_url or '',
        # A region's area tabs clip every layer to the region widened by
        # `buffer` miles (region=&buffer= on the layer endpoints); clip_url
        # is that widened shape for the map to draw. Empty everywhere else.
        'clip_region': clip_region or '',
        'buffer': buffer if clip_region else 0,
        'clip_url': clip_url(clip_region, buffer) if clip_region else '',
    }
    config['map'] = mapconfig.map_config(
        'section-map',
        container_id=f'section-map-{config["year"]}',
        # Every key above is a data attribute on the container, as it was
        # before the shared include. No shared bounds: the map frames itself
        # on the county outlines (see `fit`).
        data={**{key.replace('_', '-'): value for key, value in config.items()}, 'bounds': ''},
        features={'toolbar': True, 'expand': True, 'legend': True, 'status': True},
        # Shade by starts every section map's toolbar (map-toolbar-start.html);
        # Tweaks and Expand end it. The experiment selects live in Tweaks.
        toolbar_template='pesticides/includes/map-toolbar-start.html',
        options_template='pesticides/includes/map-options.html',
        options_label='Tweaks',
        options_icon='fa-flask-gear',
        legend_template='pesticides/includes/map-legend.html',
    )
    # After Shade by: Compare on the valley map, the boundary picker on a
    # region's area tabs.
    config['map']['start_template'] = (
        'pesticides/includes/map-toolbar.html' if toolbar
        else 'pesticides/includes/buffer-toolbar.html' if clip_region else None
    )
    return config


class MapPage(vanilla.TemplateView):
    template_name = 'pesticides/map.html'

    RELATED_MODELS = {'chemical': Chemical, 'product': Product, 'commodity': Commodity}

    def get_context_data(self, **kwargs):
        request = self.request
        year, all_years = stats.resolve_year_param(request.GET.get('year'))

        # A filter that doesn't resolve says so on the page: showing the
        # statewide map instead would look like "no use here", not "no such
        # chemical".
        related = resolve_related(request.GET, self.RELATED_MODELS)
        no_matches = any(obj is MISSING for obj in related.values())
        resolved = {param: obj for param, obj in related.items() if obj is not MISSING}

        county = scope_county(request)
        concern = scope_concern(request)

        compare = stats.resolve_compare_param(request.GET.get('compare'), year, all_years)
        map_config = section_map_config(
            year,
            chemical=resolved.get('chemical'),
            product=resolved.get('product'),
            commodity=resolved.get('commodity'),
            county=county.slug if county else None,
            all_years=all_years,
            concern=concern,
            compare=compare,
            toolbar=True,
            # Every marker layer starts on here, schools and child care too.
            show_locations=True,
        )

        filters = []
        for param, obj in list(resolved.items()) + [('county', county)]:
            if obj is None:
                continue
            params = request.GET.copy()
            params.pop(param, None)
            encoded = params.urlencode()
            filters.append({
                'label': getattr(obj, 'display_name', obj.name),
                'clear_url': f'?{encoded}' if encoded else '?',
            })

        county_map = None
        if (year or all_years) and not no_matches:
            county_map = maps.county_map(
                stats.with_rates(stats.county_totals(year, all_years, concern), year, all_years, concern),
                query=stats.scope_param(year, all_years, concern=concern),
                metric=maps.county_metric(request.GET.get('rank')),
            )

        return super().get_context_data(
            section='map',
            map_config=map_config,
            filters=filters,
            related=resolved,
            # The filter box beside the map (map-filters.html) also searches
            # by location, landing on a place's page.
            **find_field_context('overview', stats.scope_query(year, all_years, None, concern)),
            no_matches=no_matches,
            county_map=county_map,
            compare=compare,
            # Every other loaded year, newest first, for the toolbar's picker.
            compare_options=[y for y in reversed(stats.available_years()) if y != year] if year else [],
            **year_context(year, all_years, county, concern=concern),
            **kwargs,
        )


def area_filter(queryset, *, county=None, region=None, section=None, point=None, radius=None, buffer=0, field_prefix=''):
    """
    Restrict `queryset` (PesticideUse or PesticideNotice -- both have
    `county`/`mtrs` FKs) to an area. `county` combines with any of the other
    three, but only one of region/section/point applies (section wins over
    region over point). `field_prefix` lets callers reach these fields
    through a relation (e.g. 'monitor__'). `buffer` widens a region by that
    many miles (a widened county is no longer the county).
    """
    def field(name):
        return f'{field_prefix}{name}'

    if county is not None:
        queryset = queryset.filter(**{field('county'): county})

    if section is not None:
        queryset = queryset.filter(**{field('mtrs'): section})
    elif region is not None:
        if region.type == Region.Type.COUNTY and not buffer:
            queryset = queryset.filter(**{field('county'): region})
        else:
            # The cached section pks for the region, rather than a spatial
            # join evaluated per row: places.region_area() computes the
            # intersection once and caches it.
            pks = places.region_area(region, buffer).section_pks
            if not pks:
                return queryset.none()
            queryset = queryset.filter(**{field('mtrs_id__in'): pks})
    elif point is not None and radius is not None:
        queryset = queryset.filter(**{
            # Bbox prefilter first -- see radius_bbox's docstring: the planner
            # can use the geometry GiST index on bboverlaps but not on a raw
            # distance_lte, so without it this forces a full table scan.
            field('mtrs__boundary__geometry__bboverlaps'): radius_bbox(point.y, point.x, radius),
            field('mtrs__boundary__geometry__distance_lte'): (point, D(mi=radius)),
        })

    return queryset


# What a `?section=` / `?region=` sqid is allowed to resolve to. Sections are
# always MTRS squares; a "region" is a place (county/city/ZIP/place), never an
# MTRS square -- `?section=` covers those.
SECTION_REGIONS = Region.all_objects.filter(type=Region.Type.MTRS)
PLACE_REGIONS = Region.all_objects.filter(type__in=places.PLACE_REGION_TYPES)

RECORDS_SORT_FIELDS = {'date': 'application_date', 'lbs': 'lbs_chemical', 'acres': 'acres_treated'}
RECORDS_DEFAULT_SORT = '-date'
RECORDS_TOTALS_TTL = 60 * 10


class RecordsPaginator(Paginator):
    """
    `Paginator.count` normally runs its own COUNT(*) query. `RecordsBrowser`
    already has the row count from `get_totals()` (cached, computed once per
    filter set), so this takes it as a forced value instead of querying again.
    """
    def __init__(self, *args, count=None, **kwargs):
        super().__init__(*args, **kwargs)
        self._forced_count = count

    @cached_property
    def count(self):
        if self._forced_count is not None:
            return self._forced_count
        return super().count


class RecordsBrowser(NearestPageMixin, vanilla.ListView):
    """
    Filterable, paginated browser of individual PesticideUse records, with
    the interactive section map above the table. Its own class (not
    ExplorerListMixin) because the filter shape -- date range, area, method --
    doesn't fit the search/related-entity pattern the chemical/product/
    commodity lists share.
    """
    model = PesticideUse
    paginate_by = 50
    template_name = 'pesticides/records.html'

    RELATED_MODELS = {
        'chemical': Chemical,
        'product': Product,
        'commodity': Commodity,
        'region': PLACE_REGIONS,
        'section': SECTION_REGIONS,
    }

    def dispatch(self, request, *args, **kwargs):
        self._resolve_filters(request)
        return super().dispatch(request, *args, **kwargs)

    def _resolve_filters(self, request):
        self.year, self.all_years = stats.resolve_year_param(request.GET.get('year'))
        self.form = RecordsFilterForm(self._build_form_data(request.GET))
        self.form.is_valid()
        # The scope (the year picker) is the authority; the dates refine
        # within it. The inputs are bounded to the scope's range, and
        # get_date_range() clamps whatever arrives into it.
        self.form.set_bounds(*self._default_range())
        self.related = self._get_related_objects()
        self.county = self._get_county()
        self.concern = scope_concern(request)
        self.point, self.radius = self._get_point_and_radius()
        # A region filter plus ?buffer= is the region widened by that many miles.
        self.region_buffer = shapes.buffer_param(request.GET)

    def _default_range(self):
        """
        Jan 1 / Dec 31 of the resolved year, or of the whole loaded range with
        `?year=all`. (None, None) only when no data is loaded at all.
        """
        if self.all_years:
            years = stats.years_loaded()
            if years is None:
                return None, None
            return date(years[0], 1, 1), date(years[1], 12, 31)
        if not self.year:
            return None, None
        return date(self.year, 1, 1), date(self.year, 12, 31)

    def _build_form_data(self, get):
        """
        A mutable copy of the querystring with `start`/`end` defaulted to the
        resolved year's range when neither is given, so the page never
        silently lists every year's records by accident. DateField.to_python
        accepts a date object directly, so these round-trip through the form
        (and render back out) exactly like an explicitly-submitted value.
        """
        data = get.copy()
        start, end = self._default_range()
        if not data.get('start') and not data.get('end') and start:
            data['start'] = start
            data['end'] = end
        return data

    def get_date_range(self):
        """
        The (start, end) actually filtered on. Decided from the *validated*
        form, not the raw querystring: a value that fails validation (e.g.
        `?start=garbage`) leaves `cleaned_data` without it, and falling back
        to the year default there keeps the page from quietly scanning every
        year. The form still renders the bad value and its error.
        """
        data = self.form.cleaned_data
        low, high = self._default_range()
        start, end = data.get('start'), data.get('end')
        if start is None and end is None:
            return low, high
        # Clamp into the scope: a date outside the year (a hand-edited URL,
        # a browser without min/max on date inputs) narrows to the year's
        # edge rather than reaching into another year.
        if low is not None:
            start = max(start or low, low)
            end = min(end or high, high)
            if end < start:
                end = start
        return start, end

    def _get_related_objects(self):
        return resolve_related(self.request.GET, self.RELATED_MODELS)

    def _get_county(self):
        return scope_county(self.request)

    def _get_point_and_radius(self):
        return resolve_point_and_radius(self.form.cleaned_data)

    def get_filtered_queryset(self):
        if any(value is MISSING for value in self.related.values()):
            return PesticideUse.objects.none()

        data = self.form.cleaned_data
        # Deliberately unjoined -- see get_paginator()/paginate_queryset() below:
        # with the county/date filters here, Postgres badly misestimates the
        # matching row count and picks nested-loop joins across all matching
        # rows before the top-N sort/limit, even though only a page's worth
        # ever gets rendered. Ordering/filtering pks first and hydrating just
        # the page's objects afterward avoids that.
        queryset = PesticideUse.objects.all()

        start, end = self.get_date_range()
        if start:
            queryset = queryset.filter(application_date__gte=start)
        if end:
            queryset = queryset.filter(application_date__lte=end)

        queryset = area_filter(
            queryset,
            county=self.county,
            region=self.related.get('region'),
            section=self.related.get('section'),
            point=self.point,
            radius=self.radius,
            buffer=self.region_buffer,
        )

        if data.get('method'):
            queryset = queryset.filter(aerial_ground='' if data['method'] == NO_METHOD else data['method'])

        if data.get('fume_method'):
            # The pk first, so the filter is a plain column match on the
            # (partial) index rather than a join.
            method_id = FumigationMethod.objects.filter(code=data['fume_method']).values_list('pk', flat=True).first()
            queryset = queryset.filter(fume_method_id=method_id) if method_id else queryset.none()

        for param in ('chemical', 'product', 'commodity'):
            obj = self.related.get(param)
            if obj:
                queryset = queryset.filter(**{param: obj})

        if self.concern:
            queryset = stats.narrow_rows(queryset, self.concern, method_field='aerial_ground')

        return queryset

    def _get_sort(self):
        param = self.request.GET.get('sort') or RECORDS_DEFAULT_SORT
        key = param.lstrip('-')
        if key not in RECORDS_SORT_FIELDS:
            param = RECORDS_DEFAULT_SORT
            key = param.lstrip('-')
        return param, RECORDS_SORT_FIELDS[key], param.startswith('-')

    def get_queryset(self):
        queryset = self.get_filtered_queryset()
        self.sort, sort_field, desc = self._get_sort()
        if desc:
            expr = F(sort_field).desc(nulls_last=True)
            queryset = queryset.order_by(expr, '-pk')
        else:
            expr = F(sort_field).asc(nulls_last=True)
            queryset = queryset.order_by(expr, 'pk')
        return queryset

    def get_paginator(self, queryset, page_size):
        # Reuse the cached totals count instead of a second COUNT(*) query.
        return RecordsPaginator(queryset, page_size, count=self.get_totals()['applications'])

    def paginate_queryset(self, queryset, page_size):
        """
        `queryset` here is unjoined (see get_filtered_queryset()). Evaluating
        the page slice pulls just that page's pks/local columns, then a
        second query hydrates the related objects for those specific rows --
        two cheap queries instead of one that joins across every matching row.
        """
        page = super().paginate_queryset(queryset, page_size)
        page_pks = [obj.pk for obj in page.object_list]
        objects = PesticideUse.objects.select_related(
            'county', 'mtrs', 'chemical', 'product', 'commodity', 'fume_method',
        ).in_bulk(page_pks)
        # A row deleted between the pk query above and this hydration query
        # (an import can delete/reimport a year mid-request) is dropped from
        # the page rather than raising a KeyError.
        page.object_list = [objects[pk] for pk in page_pks if pk in objects]
        return page

    def _totals_cache_key(self):
        data = self.form.cleaned_data
        start, end = self.get_date_range()
        params = {
            'start': start,
            'end': end,
            # Not a form field, so data.get('county') was always None and every
            # county shared the valley's cached totals.
            'county': self.county.slug if self.county else '',
            'method': data.get('method'),
            'fume_method': data.get('fume_method'),
            'region': self.request.GET.get('region', ''),
            'buffer': self.region_buffer,
            'section': self.request.GET.get('section', ''),
            'chemical': self.request.GET.get('chemical', ''),
            'product': self.request.GET.get('product', ''),
            'commodity': self.request.GET.get('commodity', ''),
            'lat': data.get('lat'),
            'lng': data.get('lng'),
            'radius': data.get('radius'),
            'concern': self.concern,
        }
        normalized = sorted((key, str(value)) for key, value in params.items())
        digest = hashlib.sha1(repr(normalized).encode()).hexdigest()
        return f'pesticides:records-totals:v4:{digest}'

    def get_totals(self):
        key = self._totals_cache_key()
        totals = cache.get(key)
        if totals is None:
            totals = self._rollup_totals() if self._totals_from_rollup() else self._raw_totals()
            cache.set(key, totals, RECORDS_TOTALS_TTL)
        return totals

    def _totals_from_rollup(self):
        """
        Whether the rollup can give these totals exactly. It can when every
        active filter is a column of its grain (year, county, section, the
        places that resolve to sections, chemical, product, commodity, method,
        narrowing) and the date range is the whole scope. It can't for:

        - a date range that isn't the scope's whole span: the rollup's finest
          date is the month, and the range here is to the day;
        - a fumigation technique, which isn't in the grain;
        - a point and radius, which is a spatial test on section geometry
          rather than a set of section ids.

        An unresolved sqid stays raw too: the queryset is empty and costs nothing.
        """
        if any(value is MISSING for value in self.related.values()):
            return False
        if self.form.cleaned_data.get('fume_method'):
            return False
        # area_filter ignores the point when a section or region is given.
        if self.point is not None and not (self.related.get('section') or self.related.get('region')):
            return False
        scope = self._default_range()
        return scope != (None, None) and self.get_date_range() == scope

    def _rollup_filtered(self):
        """The rollup rows for the same filters get_filtered_queryset() applies to the records."""
        data = self.form.cleaned_data
        # Month 0 is a record with no application date. The records filter
        # compares dates, which never match a missing one, so the rollup must
        # leave those out as well or the counts drift.
        rows = stats.in_year(PesticideUseRollup.objects.filter(month__gte=1), self.year, self.all_years)
        rows = area_filter(
            rows, county=self.county, region=self.related.get('region'), section=self.related.get('section'),
            buffer=self.region_buffer,
        )
        if data.get('method'):
            rows = rows.filter(method='' if data['method'] == NO_METHOD else data['method'])
        for param in ('chemical', 'product', 'commodity'):
            obj = self.related.get(param)
            if obj:
                rows = rows.filter(**{param: obj})
        if self.concern:
            rows = stats.narrow_rows(rows, self.concern)
        return rows

    def _rollup_totals(self):
        """
        The totals from the pre-summed rollup instead of ~6.5M records.
        `applications` is the rollup's row count (it counts every record row,
        chemical or not), `records` and `acres` come off each report's one
        designated row, and within one chemical the per-row columns are
        already one row per report. Must equal _raw_totals().
        """
        chemical = self.related.get('chemical')
        scoped = bool(chemical and chemical is not MISSING)
        aggregate = self._rollup_filtered().aggregate(
            applications=Sum('applications'), records=Sum('records'), lbs=Sum('lbs_chemical'),
            acres=Sum(stats.acres_field_for(scoped)),
        )
        return {
            'applications': aggregate['applications'] or 0,
            'records': (aggregate['applications'] if scoped else aggregate['records']) or 0,
            'lbs': aggregate['lbs'] or 0,
            'acres': aggregate['acres'] or 0,
        }

    def _raw_totals(self):
        """The totals counted straight off the records: the slow path, and the definition the rollup must match."""
        aggregate = self.get_filtered_queryset().order_by().aggregate(
            applications=Count('id'), lbs=Sum('lbs_chemical'), acres=Sum('acres_treated'),
            # A record with several active ingredients is several rows
            # sharing (year, county, use_no); `applications` counts rows
            # (what the paginator pages through), `records` counts each
            # use report once.
            records=Count(
                Concat('year', Value('-'), 'county_id', Value('-'), 'use_no', output_field=CharField()),
                distinct=True,
            ),
        )
        chemical = self.related.get('chemical')
        scoped = bool(chemical and chemical is not MISSING)
        queryset = self.get_filtered_queryset().order_by()
        if scoped:
            acres = aggregate['acres']
        else:
            # Acres repeat on every ingredient row of a record: sum one
            # (the lowest pk) row per record.
            first_rows = queryset.values('year', 'county_id', 'use_no').annotate(first=Min('pk')).values('first')
            acres = PesticideUse.objects.filter(pk__in=first_rows).aggregate(a=Sum('acres_treated'))['a']
        return {
            'applications': aggregate['applications'] or 0,
            # Rows are one chemical's, one per record, when filtered to a chemical.
            'records': (aggregate['applications'] if scoped else aggregate['records']) or 0,
            'lbs': aggregate['lbs'] or 0,
            'acres': acres or 0,
        }

    def _clear_url(self, *params):
        return clear_url(self.request, *params)

    def get_active_filters(self):
        filters = []
        for param in ('chemical', 'product', 'commodity'):
            obj = self.related.get(param)
            if obj and obj is not MISSING:
                filters.append({'label': getattr(obj, 'display_name', obj.name), 'clear_url': self._clear_url(param)})
        # The county is visible (and clearable) in the filter form itself, so
        # it doesn't get a chip; chips are for the hidden entity/area filters.
        for param in ('region', 'section'):
            obj = self.related.get(param)
            if obj and obj is not MISSING:
                filters.append({'label': getattr(obj, 'display_name', obj.name), 'clear_url': self._clear_url(param)})
        if self.point:
            filters.append({'label': f'Within {self.radius} mi', 'clear_url': self._clear_url('lat', 'lng', 'radius')})
        return filters

    def get_summary_sentence(self, totals):
        sentence = f"{totals['records']:,} applications, {totals['lbs']:,.0f} lbs"
        descriptors = []
        label = stats.year_label(self.year, self.all_years)
        if label:
            descriptors.append(label)
        if self.county:
            descriptors.append(self.county.name)
        if self.concern:
            descriptors.append(stats.narrow_label(self.concern).lower())
        for param in ('chemical', 'product', 'commodity'):
            obj = self.related.get(param)
            if obj and obj is not MISSING:
                descriptors.append(obj.display_name)
        if descriptors:
            sentence += ' — ' + ', '.join(descriptors)
        return sentence

    def get_map_config(self):
        chemical = self.related.get('chemical')
        product = self.related.get('product')
        commodity = self.related.get('commodity')
        section = self.related.get('section')
        region = self.related.get('region')

        center, zoom, radius = resolve_map_center(
            section=section, region=region, point=self.point, radius=self.radius, county=self.county,
        )

        return section_map_config(
            self.year,
            center=center,
            zoom=zoom,
            radius=radius,
            chemical=chemical if chemical and chemical is not MISSING else None,
            product=product if product and product is not MISSING else None,
            commodity=commodity if commodity and commodity is not MISSING else None,
            county=self.county.slug if self.county else None,
            all_years=self.all_years,
            show_notices=False,
            concern=self.concern,
            method=self.form.cleaned_data.get('method') or None,
            place=region,
            framed=map_framed(section=section, region=region, point=self.point),
            **self.get_map_clip(),
        )

    def get_map_clip(self):
        """Extra section_map_config arguments; a region's Records tab clips its map."""
        return {}

    def get_map_unfiltered(self):
        """
        The table filters the map can't follow, named for the note under it.
        The map shades from the rollup, which holds months and no fumigation
        technique, so a date range or a technique narrows only the table.
        """
        unfiltered = []
        if self.get_date_range() != self._default_range():
            unfiltered.append('dates')
        if self.form.cleaned_data.get('fume_method'):
            unfiltered.append('fumigation method')
        return unfiltered

    def get_context_data(self, **kwargs):
        totals = self.get_totals()
        county_map = None
        if self.year or self.all_years:
            county_map = maps.county_map(
                stats.with_rates(stats.county_totals(self.year, self.all_years, self.concern),
                    self.year, self.all_years, self.concern),
                query=stats.scope_param(self.year, self.all_years, concern=self.concern),
                metric=maps.county_metric(self.request.GET.get('rank')),
            )
        return super().get_context_data(
            form=self.form,
            totals=totals,
            summary_sentence=self.get_summary_sentence(totals),
            sort=self.sort,
            active_filters=self.get_active_filters(),
            map_config=self.get_map_config(),
            map_unfiltered=self.get_map_unfiltered(),
            county_map=county_map,
            **find_field_context('records', stats.scope_query(self.year, self.all_years, None, self.concern)),
            # The entity pickers render the resolved objects; an unresolved
            # sqid has nothing to show, so it stays a plain hidden value.
            related={k: v for k, v in self.related.items() if v is not MISSING},
            api_docs_url=API_DOCS_URL,
            client_docs_url=CLIENT_DOCS_URL,
            section='records',
            **year_context(self.year, self.all_years, self.county, concern=self.concern),
            **kwargs,
        )


def section_county_name(section):
    """The county a section's use was reported in, off its rollup rows."""
    return (
        PesticideUseRollup.objects.filter(mtrs=section)
        .exclude(county__isnull=True)
        .order_by('county__name')
        .values_list('county__name', flat=True)
        .first()
    )


def section_summary(rows, year, all_years, records_url, lbs_field='lbs_chemical'):
    """
    The section page's numbers for `rows`: rollup rows already narrowed to
    one section. Rendered through includes/section-stats.html and
    includes/section-summary.html.
    A single section is at most a few thousand rollup rows even across every
    loaded year, so these stay live aggregates.
    """
    if year or all_years:
        totals = stats.year_totals(rows, year, lbs_field, all_years=all_years)
        by_month = stats.by_month(rows, year, lbs_field, all_years=all_years)
        chemical_count = (
            stats.real_chemicals(stats.in_year(rows, year, all_years))
            .filter(chemical__isnull=False).values('chemical').distinct().count()
        )
    else:
        totals = {'lbs': 0, 'applications': 0, 'counties': 0}
        by_month = []
        chemical_count = 0

    peak_month = None
    if by_month and any(month['lbs'] for month in by_month):
        peak = max(by_month, key=lambda month: month['lbs'])
        peak_month = calendar.month_name[peak['month']]

    top_chemicals = stats.top_related(rows, year, 'chemical', limit=stats.RELATED_LIMIT, all_years=all_years)
    top_products = stats.top_related(rows, year, 'product', lbs_field='lbs_product_once', limit=stats.RELATED_LIMIT, all_years=all_years)
    top_commodities = stats.top_related(rows, year, 'commodity', limit=stats.RELATED_LIMIT, all_years=all_years)
    return {
        'totals': totals,
        'chemical_count': chemical_count,
        'years': stats.years_loaded(),
        'by_year': stats.by_year(rows, lbs_field),
        'by_method': stats.by_method(rows, year, lbs_field, all_years=all_years) if (year or all_years) else [],
        'by_month': by_month,
        'by_year_month': stats.by_year_month(rows, lbs_field),
        'peak_month': peak_month,
        'top_chemicals': top_chemicals,
        'top_products': top_products,
        'top_commodities': top_commodities,
        'chemicals_card': _section_card('Top chemicals', 'chemicals', top_chemicals, records_url),
        'products_card': _section_card('Top products', 'products', top_products, records_url),
        'commodities_card': _section_card('Top commodities', 'commodities', top_commodities, records_url),
        'records_url': records_url,
    }


def _section_card(title, kind, rows, show_all_url, limit=stats.RELATED_LIMIT):
    """
    related-card.html dict for a section page's top lists. Unlike
    ExplorerDetailMixin.related_card (which links "Show all" to the
    chemical/product/commodity list filtered on this entity), a section's
    "Show all" always points at the records browser filtered to the section
    itself -- there's no single entity to filter by.
    """
    return {
        'title': title,
        'kind': kind,
        'rows': rows,
        'show_pct': False,
        'show_lbs': True,
        # Fewer rows than the cap means these are all of them, so there is
        # nothing for "Show all" to show.
        'complete': len(rows) < limit,
        'show_all_url': show_all_url,
    }


def _place_cards(context, concern=False, year=None, all_years=False):
    """
    The place page's top lists -- one card per kind.

    "View all" goes to the kind's own list (products, chemicals, commodities)
    when the place is a county, the one area those lists can be scoped to;
    every other place falls back to its records browser, since there's no
    list narrowed to an arbitrary area. Either way each card's link names
    what it lists (related-card.html reads `kind`).

    There is no separate chemicals-of-concern card: it repeated the chemicals
    card row for row, and those rows already carry their Prop 65 / IARC
    badges there. Under the concern scope every card is of concern anyway,
    and the chemicals card's title names the narrowing.
    """
    records_url = context['records_url']
    county = context['area'].county
    scope = stats.scope_param(year, all_years, county, concern) if county else ''

    def view_all(list_url_name):
        if county is None:
            return records_url
        return reverse(list_url_name) + (f'?{scope}' if scope else '')

    return {
        'products_card': _section_card('Top products', 'products', context['top_products'], view_all('pesticides:product-list')),
        'chemicals_card': _section_card(
            stats.chemicals_title(concern),
            'chemicals', context['top_chemicals'], view_all('pesticides:chemical-list')),
        'commodities_card': _section_card('Top commodities', 'commodities', context['top_commodities'], view_all('pesticides:commodity-list')),
    }


class SectionDetail(vanilla.DetailView):
    """
    A single MTRS square-mile section: stats, a 12-month bar chart, top
    chemicals/products/commodities, active notices, and a link into the
    records browser pre-filtered to this section.
    """
    model = Region
    lookup_field = 'sqid'
    lookup_url_kwarg = 'sqid'
    template_name = 'pesticides/section-detail.html'

    def get_queryset(self):
        return Region.all_objects.filter(type=Region.Type.MTRS)

    def get_context_data(self, **kwargs):
        section = self.object
        county_name = section_county_name(section)
        year, all_years = stats.resolve_year_param(self.request.GET.get('year'))
        concern = scope_concern(self.request)
        rows = PesticideUseRollup.objects.filter(mtrs=section)
        if concern:
            rows = stats.narrow_rows(rows, concern)

        notices = PesticideNotice.objects.filter(mtrs=section)
        upcoming_days = stats.upcoming_by_day(notices)

        year_param = stats.year_param(year, all_years)
        records_url = reverse('pesticides:records') + f'?section={section.sqid}' + (
            f'&{year_param}' if year_param else ''
        ) + (f'&{stats.NARROW_PARAM}={concern}' if concern else '')

        center = zoom = None
        if section.boundary_id:
            center, zoom = centroid(section), 13
        map_config = section_map_config(
            year, center=center, zoom=zoom, highlight=section.sqid, all_years=all_years, concern=concern,
        )

        return super().get_context_data(
            section='sections',
            county_name=county_name,
            **year_context(year, all_years, scope_county(self.request), county_scope=False, concern=concern),
            # The county picker, set to the section's county, goes to that county's place page.
            **county_switch(self.request.GET, Region.objects.counties().filter(name=county_name).first() if county_name else None),
            **section_summary(rows, year, all_years, records_url),
            upcoming=stats.notices_in_days(upcoming_days),
            upcoming_days=upcoming_days,
            upcoming_count=stats.upcoming_count(notices),
            map_config=map_config,
            api_docs_url=API_DOCS_URL,
            client_docs_url=CLIENT_DOCS_URL,
            **kwargs,
        )


NOTICE_RELATED_MODELS = {'chemical': Chemical, 'product': Product, 'region': PLACE_REGIONS, 'section': SECTION_REGIONS}
NOTICE_FIELD_MAP = {'chemical': 'chemicals', 'product': 'products'}


class NoticeList(NearestPageMixin, vanilla.ListView):
    """
    SprayDays notices of intent -- active by default (still within the grace
    period, soonest first), or the archive (past the grace period, newest
    first, optionally narrowed to a year/month) with `?past=1`. Filters via
    `area_filter` and chemical/product sqids, same shape as RecordsBrowser.
    """
    model = PesticideNotice
    paginate_by = 50
    template_name = 'pesticides/notice-list.html'

    def dispatch(self, request, *args, **kwargs):
        self.form = NoticeFilterForm(request.GET)
        self.form.is_valid()
        self.related = resolve_related(request.GET, NOTICE_RELATED_MODELS)
        self.county = scope_county(request)
        self.concern = scope_concern(request)
        self.point, self.radius = resolve_point_and_radius(self.form.cleaned_data)
        self.region_buffer = shapes.buffer_param(request.GET)
        self.mode = 'past' if self.form.cleaned_data.get('past') else 'active'
        # The archive's year and month mean nothing to the active notices; a
        # stale one in the address (Scheduled chosen after a month) is ignored.
        data = self.form.cleaned_data
        self.archive_year = data.get('archive_year') if self.mode == 'past' else None
        month = data.get('month') if self.mode == 'past' else None
        # `month=all` is the explicit "every month" choice; a month is a number.
        self.archive_all = month == 'all'
        # A month means nothing without its year; it counts as no month.
        self.archive_month = None if self.archive_all or not self.archive_year else month
        self.archive_defaulted = False
        self._archive_months = None
        self.year, self.all_years = stats.resolve_year_param(request.GET.get('year'))
        # Past with no month asked for lands on the newest month that has an
        # archived notice under the page's filters; none, and it's all (empty).
        if self.mode == 'past' and not (self.archive_all or self.archive_year or self.archive_month):
            months = self.get_archive_months()
            if months:
                self.archive_year, self.archive_month = months[0]['year'], months[0]['month']
                self.archive_defaulted = True
        return super().dispatch(request, *args, **kwargs)

    def filtered_notices(self):
        """
        The notices the page's own filters let through -- its area, method,
        product/chemical and narrowing -- whatever the mode or month: what the
        list shows and the archive's month counts both start from it.
        """
        if any(value is MISSING for value in self.related.values()):
            return PesticideNotice.objects.none()

        queryset = area_filter(
            PesticideNotice.objects.all(),
            county=self.county,
            region=self.related.get('region'),
            section=self.related.get('section'),
            point=self.point,
            radius=self.radius,
            buffer=self.region_buffer,
        )

        data = self.form.cleaned_data
        if data.get('method'):
            queryset = queryset.filter(application_method__iexact=data['method'])
        for param, field in NOTICE_FIELD_MAP.items():
            obj = self.related.get(param)
            if obj:
                queryset = queryset.filter(**{field: obj})

        if self.concern:
            queryset = stats.narrow_notices(queryset, self.concern)
        return queryset

    def get_queryset(self):
        queryset = self.filtered_notices().select_related('county', 'mtrs').prefetch_related('chemicals', 'products')

        if self.mode == 'past':
            cutoff = timezone.now() - timedelta(days=stats.NOTICE_GRACE_DAYS)
            queryset = queryset.filter(scheduled_application__lt=cutoff)
            bounds = stats.local_month_bounds(self.archive_year, self.archive_month)
            if bounds is not None:
                start, end = bounds
                queryset = queryset.filter(scheduled_application__gte=start, scheduled_application__lt=end)
            queryset = queryset.order_by('-scheduled_application')
        else:
            queryset = stats._upcoming(queryset).order_by('scheduled_application')

        return queryset

    def get_archive_months(self):
        """
        Last 24 months (in America/Los_Angeles) with an archived notice the
        page's filters let through, newest first -- the counts are what a
        click on each shows (a county page's, not the valley's).
        """
        if self.mode != 'past':
            return []
        if self._archive_months is None:
            self._archive_months = self._build_archive_months()
        return self._archive_months

    def _build_archive_months(self):
        cutoff = timezone.now() - timedelta(days=stats.NOTICE_GRACE_DAYS)
        months = (
            self.filtered_notices()
            .filter(scheduled_application__lt=cutoff)
            .annotate(month=TruncMonth('scheduled_application', tzinfo=settings.DEFAULT_TIMEZONE))
            .values('month')
            # Distinct: the narrowing joins a notice's chemicals.
            .annotate(count=Count('id', distinct=True))
            .order_by('-month')[:24]
        )
        return [
            {
                'year': row['month'].year,
                'month': row['month'].month,
                'label': f"{calendar.month_name[row['month'].month]} {row['month'].year}",
                'count': row['count'],
            }
            for row in months
        ]

    def get_active_filters(self):
        filters = []
        for param in ('product', 'chemical'):
            obj = self.related.get(param)
            if obj and obj is not MISSING:
                filters.append({'label': getattr(obj, 'display_name', obj.name), 'clear_url': clear_url(self.request, param)})
        for param in ('region', 'section'):
            obj = self.related.get(param)
            if obj and obj is not MISSING:
                filters.append({'label': getattr(obj, 'display_name', obj.name), 'clear_url': clear_url(self.request, param)})
        if self.point:
            filters.append({'label': f'Within {self.radius} mi', 'clear_url': clear_url(self.request, 'lat', 'lng', 'radius')})
        return filters

    def get_clear_filters_url(self):
        """Where "Clear filters" goes: the list in its mode, nothing else."""
        return self.request.path + ('?past=1' if self.mode == 'past' else '')

    def get_list_mode_params(self):
        """The query string that keeps the list in its mode (and month) from a link built elsewhere; '' in scheduled mode."""
        if self.mode != 'past':
            return ''
        params = {'past': 1}
        if self.archive_year:
            params['archive_year'] = self.archive_year
        if self.archive_month:
            params['month'] = self.archive_month
        elif self.archive_all:
            params['month'] = 'all'
        return urlencode(params)

    def get_notices_url(self):
        """The map's notices endpoint: the active one, or the archive's (in its month, if one is chosen)."""
        if self.mode != 'past':
            return None
        url = reverse('api:v2:pesticides:notice-archive')
        params = {}
        if self.archive_year:
            params['year'] = self.archive_year
            if self.archive_month:
                params['month'] = self.archive_month
        if params:
            url += '?' + urlencode(params)
        return url

    def get_map_config(self):
        chemical = self.related.get('chemical')
        product = self.related.get('product')
        section = self.related.get('section')
        region = self.related.get('region')

        center, zoom, radius = resolve_map_center(
            section=section, region=region, point=self.point, radius=self.radius, county=self.county,
        )

        return section_map_config(
            stats.latest_year(),
            center=center,
            zoom=zoom,
            radius=radius,
            chemical=chemical if chemical and chemical is not MISSING else None,
            product=product if product and product is not MISSING else None,
            county=self.county.slug if self.county else None,
            concern=self.concern,
            notices_url=self.get_notices_url(),
            section_notices_extra=self.get_list_mode_params(),
            notice_method=self.form.cleaned_data.get('method') or None,
            place=region,
            framed=map_framed(section=section, region=region, point=self.point),
        )

    def get_context_data(self, **kwargs):
        # The site-wide `?year=` picker doesn't apply to notices (they're
        # scheduled, not reported by year), but the nav links still carry it,
        # so take the scope context and drop year_options -- that's what
        # keeps the year picker from rendering here. The county picker stays.
        year_ctx = year_context(self.year, self.all_years, self.county, concern=self.concern)
        year_ctx.pop('year_options', None)
        return super().get_context_data(
            form=self.form,
            section='notices',
            mode=self.mode,
            count=paginated_count(kwargs),
            map_config=self.get_map_config(),
            active_filters=self.get_active_filters(),
            archive_months=self.get_archive_months(),
            clear_filters_url=self.get_clear_filters_url(),
            filter_year=self.archive_year,
            filter_month=self.archive_month,
            filter_all_months=self.archive_all,
            filter_month_defaulted=self.archive_defaulted,
            filter_month_label=f'{calendar.month_name[self.archive_month]} {self.archive_year}' if self.archive_year and self.archive_month else '',
            **find_field_context('notices', stats.scope_query(None, False, None, self.concern)),
            **year_ctx,
            **kwargs,
        )


class NoticeDetail(vanilla.DetailView):
    """
    A single notice of intent: whether it's still active (within the 4-day
    grace period), its area/method/materials, a map, other active notices in
    the same section, and the SprayDays sign-up link.
    """
    model = PesticideNotice
    lookup_field = 'sqid'
    lookup_url_kwarg = 'sqid'
    template_name = 'pesticides/notice-detail.html'

    def get_queryset(self):
        return PesticideNotice.objects.select_related('county', 'mtrs').prefetch_related('chemicals', 'products')

    def get_context_data(self, **kwargs):
        notice = self.object
        is_active = notice.scheduled_application >= timezone.now() - timedelta(days=stats.NOTICE_GRACE_DAYS)
        window_end = notice.scheduled_application + timedelta(days=stats.NOTICE_GRACE_DAYS)

        # SprayDays locates a notice to its square-mile section, not a field,
        # so frame and highlight the section (as SectionDetail does) and only
        # fall back to the pin when the notice has no section boundary.
        center = highlight = None
        if notice.mtrs_id and notice.mtrs.boundary_id:
            center, highlight = centroid(notice.mtrs), notice.mtrs.sqid
        elif notice.point:
            center = f'{notice.point.y:.4f},{notice.point.x:.4f}'
        map_config = section_map_config(stats.latest_year(), center=center, zoom=13 if center else None, highlight=highlight)

        related_notices = PesticideNotice.objects.none()
        if notice.mtrs_id:
            related_notices = (
                stats._upcoming(PesticideNotice.objects.filter(mtrs_id=notice.mtrs_id))
                .exclude(pk=notice.pk)
                .select_related('county', 'mtrs')
                .prefetch_related('chemicals', 'products')
                .order_by('scheduled_application')[:5]
            )

        if notice.mtrs_id:
            records_url = reverse('pesticides:records') + f'?section={notice.mtrs.sqid}'
        elif notice.county_id:
            records_url = reverse('pesticides:records') + f'?county={notice.county.slug}'
        else:
            records_url = reverse('pesticides:records')

        # Same scope context as the notices list: the year picker doesn't
        # apply to a notice (it's scheduled, not reported by year), so
        # year_options comes back out, and the county picker and the
        # chemicals-of-concern toggle stay. Without this the scope bar here
        # would be breadcrumbs only, with the toggle appearing and
        # disappearing between the list and a notice on it.
        year, all_years = stats.resolve_year_param(self.request.GET.get('year'))
        scope = year_context(year, all_years, scope_county(self.request), concern=scope_concern(self.request))
        scope.pop('year_options', None)

        return super().get_context_data(
            section='notices',
            **scope,
            is_active=is_active,
            window_end=window_end,
            map_config=map_config,
            related_notices=related_notices,
            records_url=records_url,
            **kwargs,
        )


# A place page's tabs, in order: (key, label, icon, icon class). Each is its
# own URL (region/<sqid>/<slug>/<key>/, near/<key>/), Overview the page itself.
AREA_TABS = (
    ('overview', 'Overview', 'fa-map', 'is-map'),
    ('records', 'Records', 'fa-table-list', 'is-records'),
    ('notices', 'SprayDays', 'fa-calendar-clock', 'is-notices'),
    ('schools', 'Schools', 'fa-school', 'is-commodities'),
)
# A pesticides tab and the emissions tab for the same thing; any other opens its Overview.
EMISSIONS_TABS = {'schools': 'schools'}
# The Valley-wide page for a place tab: where a place page's "All counties" goes.
VALLEY_TAB_URLS = {
    'overview': 'pesticides:home',
    'records': 'pesticides:records',
    'notices': 'pesticides:notice-list',
}


def county_switch(params, county, tab='overview'):
    """The county picker on a place or section page, set to its county (headers.county_switch)."""
    valley = VALLEY_TAB_URLS.get(tab)
    return headers.county_switch(
        params, county, url_method='get_pesticides_tab_url', tab=tab, valley_url=reverse(valley) if valley else None,
    )


class AreaPageMixin:
    """
    What every tab of a place page shares -- a region's or a near-me
    point's: the area, its header and tab row (regions/includes/area-header.html),
    the page's scope (year and narrowing; a place page is its own county),
    and a tab's URL. The region and near-me mixins below say which area.
    """
    tab = 'overview'
    # Miles the region's shape is widened by; only a region's page has one.
    buffer = 0

    def get_area(self):
        raise NotImplementedError

    def map_clip(self):
        """section_map_config's clip arguments: a region's tabs clip their map, near-me never does."""
        return {}

    def area_tab_url(self, key):
        raise NotImplementedError

    def emissions_url(self):
        """The same place in the emissions explorer, on the matching tab where it has one."""
        raise NotImplementedError

    @cached_property
    def area(self):
        return self.get_area()

    @cached_property
    def scope(self):
        year, all_years = stats.resolve_year_param(self.request.GET.get('year'))
        return year, all_years, scope_concern(self.request)

    def scope_query(self):
        """The page's scope for a link to another of its tabs ('year=2023&narrow=...')."""
        year, all_years, concern = self.scope
        query = stats.scope_query(year, all_years, None, concern).lstrip('?')
        if self.buffer:
            query = f'{query}&buffer={self.buffer}' if query else f'buffer={self.buffer}'
        return query

    def available_tabs(self):
        """Which tabs this area has something for; Overview, Records and Notices always do."""
        return {
            'overview': True,
            'notices': True,
            'records': True,
            'schools': self.area.locations().exists(),
        }

    def tabs(self):
        available = self.available_tabs()
        return [
            {'key': key, 'label': label, 'icon': icon, 'icon_class': icon_class,
             'url': self.area_tab_url(key), 'current': key == self.tab}
            for key, label, icon, icon_class in AREA_TABS
            if available[key] or key == self.tab
        ]

    def header_context(self):
        area = self.area
        crumbs = []
        if area.kind == 'point':
            kind, links = headers.point_kind(area.radius), []
        else:
            # The same gray line and links as the emissions header.
            query = self.scope_query()
            scope_qs = f'?{query}' if query else ''
            header = headers.region_header(area.region, url_method='get_pesticides_tab_url', tab=self.tab, scope_qs=scope_qs)
            kind, links = header['kind'], header['header_links']
            if header['county'] is not None:
                crumbs.append({'label': header['county'].name, 'url': header['county'].get_pesticides_url() + scope_qs})
        crumbs.append({'label': area.page_title, 'url': self.area_tab_url('overview')})
        return {
            'name': area.label,
            'title_name': area.page_title,
            'kind': kind,
            'header_links': links,
            'tabs': self.tabs(),
            'tab_links': [{'label': 'Emissions', 'url': self.emissions_url(),
                           'icon': 'fa-industry-windows', 'icon_class': 'is-emissions'}],
            'explorer_base': 'pesticides/base.html',
            'area_crumbs': crumbs,
            **self.buffer_context(),
        }

    def buffer_context(self):
        return {}

    def tab_scope_context(self):
        year, all_years, concern = self.scope
        return year_context(year, all_years, scope_county(self.request), county_scope=False, concern=concern)


class RegionAreaMixin(AreaPageMixin):
    """
    A place page for a county/city/ZIP/district/AB 617 `Region`. MTRS sections
    aren't included -- SectionDetail already covers those -- so an
    out-of-range `type` (including MTRS) 404s the same as an unresolved sqid.
    """

    # In dispatch, not get: a tab built on another view (the Records tab on
    # RecordsBrowser) reads the area in its own dispatch.
    def dispatch(self, request, *args, **kwargs):
        region = (
            Region.all_objects
            .filter(sqid=kwargs['sqid'], type__in=places.PLACE_REGION_TYPES)
            .select_related('boundary')
            .first()
        )
        if region is None or not region.boundary_id:
            raise Http404
        if region.slug != kwargs['slug']:
            canonical = region.get_pesticides_tab_url(self.tab)
            query = request.GET.urlencode()
            return redirect(f'{canonical}?{query}' if query else canonical, permanent=True)
        self.region = region
        return super().dispatch(request, *args, **kwargs)

    @cached_property
    def buffer(self):
        return shapes.buffer_param(self.request.GET)

    def get_area(self):
        return places.region_area(self.region, self.buffer)

    def map_clip(self):
        return {'clip_region': self.region.sqid, 'buffer': self.buffer}

    def buffer_context(self):
        params = getattr(self, 'original_query', None)
        return {
            'buffer': self.buffer,
            'buffer_options': shapes.buffer_options(self.request, self.buffer, params=params),
            # The numbers on every tab cover the widened region; the header says so.
            'buffer_note': shapes.buffer_note(self.request, self.buffer, params=params),
        }

    def area_tab_url(self, key):
        url = self.region.get_pesticides_tab_url(key)
        query = self.scope_query()
        return f'{url}?{query}' if query else url

    def emissions_url(self):
        # No scope: the two explorers' years don't line up.
        return self.region.get_emissions_tab_url(EMISSIONS_TABS.get(self.tab, 'overview'))

    def tab_scope_context(self):
        # The county picker, set to the region's county, switches county on the same tab;
        # a narrowed list tab's links keep what the reader asked for, not the place's own filter.
        region = self.region
        county = region if region.type == Region.Type.COUNTY else Region.objects.get_county_region(region)
        params = getattr(self, 'original_query', None) or self.request.GET
        return {**super().tab_scope_context(), **county_switch(params, county, self.tab)}


class NearMeAreaMixin(AreaPageMixin):
    """
    A place page centered on a lat/lng from the address bar (?lat=&lng=&
    radius=&label=), never stored server-side. Coordinates are validated in
    get() -- an invalid or missing pair bounces to the landing page's find
    form rather than rendering a broken page.
    """

    def _parse_coords(self, data):
        try:
            lat = float(data['lat'])
            lng = float(data['lng'])
        except (KeyError, TypeError, ValueError):
            return None, None, None
        if not (math.isfinite(lat) and math.isfinite(lng)):
            return None, None, None
        if not (-90 <= lat <= 90 and -180 <= lng <= 180):
            return None, None, None
        try:
            radius = int(data.get('radius', 1))
        except (TypeError, ValueError):
            return None, None, None
        if radius not in places.RADIUS_CHOICES:
            return None, None, None
        return lat, lng, radius

    def dispatch(self, request, *args, **kwargs):
        lat, lng, radius = self._parse_coords(request.GET)
        if lat is None:
            return redirect(reverse('pesticides:home') + '?find=1')
        self.lat, self.lng, self.radius = lat, lng, radius
        # Truncate here, on the request's own GET, so every link built from
        # it below (year picker, radius switcher, tabs) carries the same
        # already-truncated label instead of the raw oversized one.
        label = request.GET.get('label')
        if label and len(label) > 120:
            request.GET = request.GET.copy()
            request.GET['label'] = label[:120]
        return super().dispatch(request, *args, **kwargs)

    def get_area(self):
        label = (self.request.GET.get('label') or f'{self.lat:.3f}, {self.lng:.3f}')[:120]
        return places.point_area(self.lat, self.lng, self.radius, label=label)

    def point_query(self, **changes):
        """The point's own parameters (lat, lng, radius, label) plus the scope."""
        params = {'lat': self.request.GET.get('lat'), 'lng': self.request.GET.get('lng'),
                  'radius': self.radius, 'label': self.request.GET.get('label') or ''}
        params.update(changes)
        query = urlencode({key: value for key, value in params.items() if value not in (None, '')})
        scope = self.scope_query()
        return f'{query}&{scope}' if scope else query

    def area_tab_url(self, key):
        name = 'pesticides:near-me' if key == 'overview' else f'pesticides:near-me-{key}'
        return f'{reverse(name)}?{self.point_query()}'

    def emissions_url(self):
        tab = EMISSIONS_TABS.get(self.tab)
        params = {'lat': self.request.GET.get('lat'), 'lng': self.request.GET.get('lng'),
                  'radius': self.radius, 'label': self.request.GET.get('label') or ''}
        query = urlencode({key: value for key, value in params.items() if value not in (None, '')})
        return f"{reverse(f'emissions:near-me-{tab}' if tab else 'emissions:near-me')}?{query}"

    def header_context(self):
        context = super().header_context()
        path = self.request.path
        context['radius_options'] = [
            {'miles': miles, 'url': f'{path}?{self.point_query(radius=miles)}', 'current': miles == self.radius}
            for miles in places.RADIUS_CHOICES
        ]
        return context


class AreaOverviewMixin:
    """
    A place page's Overview: its stats, map, notices line, trends and top
    lists, then the places in and around it.
    """
    template_name = 'pesticides/place.html'

    def get_context_data(self, **kwargs):
        year, all_years, concern = self.scope
        area = self.area
        context = places.place_context(area, year, all_years, concern, params=self.request.GET, clip=self.map_clip())
        extra = {}
        if area.kind == 'region':
            # Not part of place_context: that block is cached per area and
            # year, and the compared year is the reader's choice.
            movers_rows = area.rollup_rows()
            if concern:
                movers_rows = stats.narrow_rows(movers_rows, concern)
            extra['movers'] = movers_context(movers_rows, year, all_years, 'chemical', key=('place', area.cache_key(), concern or ''))
        return super().get_context_data(
            section=None,
            years=stats.years_loaded(),
            **context,
            **_place_cards(context, concern, year, all_years),
            **extra,
            within=places.regions_within(area.region) if area.kind == 'region' else None,
            **self.header_context(),
            **self.tab_scope_context(),
            notices_tab_url=self.area_tab_url('notices'),
            api_docs_url=API_DOCS_URL,
            client_docs_url=CLIENT_DOCS_URL,
            **kwargs,
        )


class AreaNarrowedListMixin:
    """
    A place tab that narrows one of the explorer's list browsers to the
    place: the place's own filter is added to the request before the browser
    reads it, and isn't offered as a chip to clear -- the tab is the place.
    """

    def dispatch(self, request, *args, **kwargs):
        # What the reader asked for, before the place's own filter goes in:
        # the toolbar's links are built from this.
        self.original_query = request.GET
        params = request.GET.copy()
        for key, value in self.area.area_params().items():
            params[key] = value
        request.GET = params
        return super().dispatch(request, *args, **kwargs)

    def get_active_filters(self):
        region = self.area.region
        own = {region.name, getattr(region, 'display_name', region.name)} if region is not None else set()
        return [chip for chip in super().get_active_filters()
            if chip['label'] not in own and not chip['label'].startswith('Within ')]


class AreaNoticesMixin(AreaNarrowedListMixin):
    """
    A place page's Notices tab: the notice list (NoticeList) narrowed to the
    place -- its filters, archive, map and rows -- under the place's header
    and tabs, with a stat row on the notices it lists (scheduled now, or past
    ones). The place's own filter comes from AreaNarrowedListMixin.
    """
    template_name = 'pesticides/area-notices.html'

    def get_clear_filters_url(self):
        url = self.area_tab_url('notices')
        if self.mode == 'past':
            url += ('&' if '?' in url else '?') + 'past=1'
        return url

    def get_map_config(self):
        year, all_years, concern = self.scope
        chemical = self.related.get('chemical')
        product = self.related.get('product')
        return section_map_config(
            year, all_years=all_years, concern=concern,
            chemical=chemical if chemical and chemical is not MISSING else None,
            product=product if product and product is not MISSING else None,
            notices_url=self.get_notices_url(),
            section_notices_extra=self.get_list_mode_params(),
            notice_method=self.form.cleaned_data.get('method') or None,
            **self.map_clip(),
            **self.area.map_kwargs(),
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context.update(
            section=None,
            area=self.area,
            tab_label='SprayDays',
            # The page is the place: no Search by location (NoticeList's).
            find_field=False,
            # What the list below it adds up to: its mode, month and filters.
            notice_stats=stats.notice_summary(self.get_queryset()),
            **self.header_context(),
            **self.tab_scope_context(),
        )
        return context


class AreaRecordsMixin(AreaNarrowedListMixin):
    """
    A place page's Records tab: the records browser (RecordsBrowser) narrowed
    to the place -- its stats, map, filters and table -- under the place's
    header and tabs. The place's own filter (its region, county, or point
    and radius) comes from AreaNarrowedListMixin.
    """
    template_name = 'pesticides/area-records.html'

    def get_map_clip(self):
        # The browser's own map has no place outline; draw the area's, like the other tabs.
        clip = self.map_clip()
        outline_url = self.area.map_kwargs().get('outline_url')
        if outline_url:
            clip['outline_url'] = outline_url
        return clip

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context.update(
            section=None,
            area=self.area,
            tab_label='Records',
            # The page is the place: no Search by location (RecordsBrowser's).
            find_field=False,
            **self.header_context(),
            **self.tab_scope_context(),
        )
        return context


class AreaSchoolsMixin:
    """
    A place page's Schools tab: the schools and child care centers in it,
    each with the use reported around it, on the map with them on. A school
    district's page adds who goes to school there and its run-by filter;
    anywhere else, the school districts the place overlaps.
    """
    template_name = 'pesticides/area-schools.html'

    def get(self, request, *args, **kwargs):
        if request.GET.get('format') == 'csv':
            return self.schools_csv()
        return super().get(request, *args, **kwargs)

    def district(self):
        """The school district this page is, or None (and None past its boundary: the page is then more than the district)."""
        area = self.area
        if self.buffer:
            return None
        return area.region if area.kind == 'region' and area.region.type == Region.Type.SCHOOL_DISTRICT else None

    def schools_csv(self):
        """Every site the table's filters and sort match, as CSV: not just the page of it."""
        year, all_years, concern = self.scope
        groups = places.area_schools(self.area, year, all_years, concern=concern)
        rows = places.schools_panel(groups, self.request.GET, district=self.district())['rows']
        place = self.area.region.slug if self.area.kind == 'region' else 'near-me'
        period = 'all-years' if all_years else str(year)
        response = HttpResponse(content_type='text/csv')
        response['Content-Disposition'] = f'attachment; filename="schools-{place}-{period}.csv"'
        writer = csv.writer(response)
        writer.writerow(['name', 'type', 'licenses', 'city', 'district', 'lbs_nearby', 'applications_nearby', 'section', 'latitude', 'longitude'])
        for row in rows:
            point = row['location'].point
            writer.writerow([
                row['display_name'], row['type_label'], row['licenses'], row['display_city'], row['run_by_name'],
                '' if row['lbs'] is None else round(row['lbs'], 1), row['applications'] or 0,
                row['section_mtrs'] or '', f'{point.y:.5f}', f'{point.x:.5f}',
            ])
        return response

    def get_context_data(self, **kwargs):
        year, all_years, concern = self.scope
        area = self.area
        district = self.district()
        groups = places.area_schools(area, year, all_years, concern=concern)
        schools = places.schools_panel(groups, self.request.GET, district=district)
        # A page of the table at a time, like the other browsers; get_page
        # turns a junk or out-of-range ?page= into the first or last page.
        page_obj = Paginator(schools['rows'], places.SCHOOLS_PER_PAGE).get_page(self.request.GET.get('page'))
        schools['rows'] = page_obj.object_list
        # A district's own page is the district; anywhere else, those it overlaps.
        districts = places.area_districts(area) if district is None else []
        point_hidden = []
        if area.kind == 'point':
            point_hidden = [{'name': key, 'value': self.request.GET.get(key)}
                for key in ('lat', 'lng', 'radius', 'label') if self.request.GET.get(key)]
        rows = groups['run_by'] + groups['others']
        child_care = sum(1 for row in rows if row['type'] == Location.Type.CHILD_CARE)
        return super().get_context_data(
            section=None,
            area=area,
            tab_label='Schools',
            schools=schools,
            page_obj=page_obj,
            is_paginated=page_obj.has_other_pages(),
            school_count=len(rows) - child_care,
            child_care_count=child_care,
            district=district,
            district_demographics=places.district_demographics(district) if district else None,
            school_districts=districts,
            districts_hidden=sum(1 for d in districts if d['is_collapsed']),
            point_hidden=point_hidden,
            map_config=section_map_config(
                year, all_years=all_years, show_locations=True, concern=concern,
                show_all_sections=True, locations_area=area.locations_area(), **self.map_clip(), **area.map_kwargs(),
                location_ids=[row['location'].sqid for row in schools['rows']] if schools['is_filtered'] else None,
            ),
            **self.header_context(),
            **self.tab_scope_context(),
            **kwargs,
        )


class NearMe(NearMeAreaMixin, AreaOverviewMixin, vanilla.TemplateView):
    pass


class RegionPage(RegionAreaMixin, AreaOverviewMixin, vanilla.TemplateView):
    pass


class NearMeNotices(NearMeAreaMixin, AreaNoticesMixin, NoticeList):
    tab = 'notices'


class RegionNotices(RegionAreaMixin, AreaNoticesMixin, NoticeList):
    tab = 'notices'


class NearMeRecords(NearMeAreaMixin, AreaRecordsMixin, RecordsBrowser):
    tab = 'records'


class RegionRecords(RegionAreaMixin, AreaRecordsMixin, RecordsBrowser):
    tab = 'records'


class NearMeSchools(NearMeAreaMixin, AreaSchoolsMixin, vanilla.TemplateView):
    tab = 'schools'


class RegionSchools(RegionAreaMixin, AreaSchoolsMixin, vanilla.TemplateView):
    tab = 'schools'


class CommunityRedirect(RedirectView):
    """The old Community tab: its In and around is at the foot of Overview now."""
    permanent = True
    query_string = True

    def get_redirect_url(self, *args, **kwargs):
        return f'{super().get_redirect_url(*args, **kwargs)}#in-and-around'
