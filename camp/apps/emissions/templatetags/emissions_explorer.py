import math
import uuid

from django import template
from django.contrib.humanize.templatetags.humanize import ordinal
from django.urls import reverse
from django.utils.html import format_html

from camp.apps.emissions import cepam, dairies, sectors, stats
from camp.apps.emissions.names import facility_name as _facility_name

register = template.Library()


@register.filter
def quantity(value):
    """
    A number already in its display unit: whole from 100 up, where a decimal
    on an inventory estimate is false precision ('1,456', '214'), else to one
    decimal ('8.2', '<0.1', '0.0'); '—' for none.
    """
    if value is None:
        return '—'
    value = float(value)
    if value and abs(value) < 0.05:
        return '<0.1'
    if abs(value) >= 99.95:
        return f'{value:,.0f}'
    return f'{value:,.1f}'


@register.filter
def share_pct(value):
    """
    A share of the Valley total (0-1) as a percent with the precision small
    shares need: '24%', '1.2%', '0.03%', '<0.01%', '0%', '—'.
    """
    if value is None:
        return '—'
    value = float(value)
    if value == 0:
        return '0%'
    pct = value * 100
    if pct < 0.01:
        return '<0.01%'
    if pct < 0.1:
        return f'{pct:.2f}%'
    if pct < 10:
        return f'{pct:.1f}%'
    return f'{pct:.0f}%'


@register.filter
def amount(value, pollutant):
    """A pollutant amount (already in its display unit) formatted: a percent for a weighted measure, else quantity()."""
    if pollutant.unit == 'share':
        return share_pct(pollutant.display(value))
    return quantity(pollutant.display(value))


@register.filter
def record_amount(value, pollutant):
    """
    amount() for one facility record's own value, never an aggregate. CARB
    rounds PM2.5 to 0.001 t, so a record's 0 is an estimate under that and
    its NULL is no estimate; an aggregate's 0 only means nothing was summed.
    """
    if pollutant.key == 'pm25':
        if value is None:
            return 'No CARB estimate'
        if float(value) == 0:
            return 'under 0.001'
    return amount(value, pollutant)


@register.filter
def signed_amount(value, pollutant):
    """amount() with its sign: '+1,456', '−8.2' (the movers board's change column)."""
    text = amount(abs(value), pollutant)
    return f'+{text}' if value >= 0 else f'−{text}'


@register.filter
def percent(share):
    if share is None:
        return '—'
    if 0 < share < 0.01:
        return '<1%'
    return f'{share * 100:.0f}%'


@register.filter
def percentile(value):
    """
    A CalEnviroScreen percentile as an ordinal ("99th"), rounded down: OEHHA's
    top tracts score 99.5-99.99, which rounding would call a "100th"
    percentile no tract has.
    """
    if value is None:
        return ''
    return ordinal(max(1, math.floor(value)))


@register.filter
def width_pct(share):
    """A CSS width for a share bar."""
    return f'{(share or 0) * 100:.2f}%'


@register.filter
def signed_pct(pct):
    return f'+{pct:.0f}%' if pct >= 0 else f'−{abs(pct):.0f}%'


@register.simple_tag
def sector_description(sector):
    return sectors.sector_description(sector)


@register.simple_tag
def sic_title(sic):
    return sectors.sic_title(sic)


def _change_sentence(by_year, year):
    if year is None or by_year.get(year) is None or not by_year.get(year - 1):
        return ''
    pct = (by_year[year] - by_year[year - 1]) / by_year[year - 1] * 100
    if abs(pct) < 0.5:
        return f'Unchanged from {year - 1}'
    return f"{'Up' if pct > 0 else 'Down'} {abs(pct):.0f}% from {year - 1}"


@register.filter
def year_change(points, year):
    """
    A stat's subtext from a by-year series: "down 6% from 2023", "unchanged
    from 2023", or '' when the year before has nothing to compare with.
    """
    by_year = {row['year']: row['value'] for row in points or []}
    sentence = _change_sentence(by_year, year)
    return sentence[:1].lower() + sentence[1:]


@register.inclusion_tag('pesticides/includes/trend-chart.html')
def emissions_trend_chart(points, pollutant, year=None, title=None, heading=None, height=None, show_sentence=True):
    """
    The by-year trend, drawn by js/pesticides/charts.js from the payload this
    embeds (same markup and chart type as the pesticides trend). `heading`, if
    given, is an h2 over it that goes when the chart does (no data).
    `show_sentence=False` (the home page, where the stat row already says
    the change) still passes `year` so the chart highlights it, but drops
    the "Down X% from YEAR" caption trend-chart.html would otherwise add.
    """
    rows = sorted(points, key=lambda row: row['year'])
    years = [row['year'] for row in rows]
    values = [pollutant.display(row['value']) or 0 for row in rows]
    unit = pollutant.unit
    if unit == 'share':
        values = [value * 100 for value in values]
        unit = '%'
    default_title = (
        f'{pollutant.label} toxics, share of Valley total by year (%)' if unit == '%'
        else f'{pollutant.label} by year ({unit}/yr)'
    )
    return {
        'chart_id': f'chart-{uuid.uuid4().hex[:8]}',
        'chart': {
            'type': 'line',
            'unit': unit,
            'x': years,
            'y': values,
            'selected': year if year in years else None,
            'height': height,
        },
        # A series of zeros (a facility that never reported the pollutant) is no chart.
        'has_data': any(values),
        'title': title or default_title,
        'heading': heading,
        'sentence': _change_sentence(dict(zip(years, values)), year) if show_sentence else '',
        'first_year': years[0] if years else None,
        'last_year': years[-1] if years else None,
    }


@register.filter
def lookup(mapping, key):
    """mapping[key], or '' when there's no such key (or no mapping)."""
    try:
        return mapping.get(key, '')
    except AttributeError:
        return ''


@register.filter
def facility_name(value):
    """A facility name for display, title-cased (names.facility_name): for a row that's a dict or a plain name string, not a Facility instance (which has .display_name)."""
    if isinstance(value, dict):
        value = value.get('name')
    return _facility_name(value)


@register.filter
def display_city(value):
    """A facility's raw address city, cleaned for display (stats.display_city); '' for CARB's non-place strings."""
    return stats.display_city(value)


@register.simple_tag(takes_context=True)
def dairy_city(context, dairy):
    """A dairy's mailing city, linked to the city's (or CDP's) dairy page when it has one; the text is the city as stored."""
    city = (dairy.address or {}).get('city') or ''
    url = dairies.city_url(city)
    if not url:
        return city
    return format_html('<a href="{}{}">{}</a>', url, context.get('region_qs', ''), city)


@register.filter
def dollars_short(value):
    """A dollar amount for a stat: '$75.2M', '$840K', '$950'; '—' for none."""
    if value is None:
        return '—'
    value = float(value)
    for size, suffix in ((1e9, 'B'), (1e6, 'M'), (1e3, 'K')):
        if abs(value) >= size:
            return f'${value / size:.1f}'.removesuffix('.0') + suffix
    return f'${value:,.0f}'


@register.filter
def whole(value):
    """A head count, rounded, with commas: '2,310'; '—' for none (a blank CADD count)."""
    if value is None or value == '':
        return '—'
    return f'{round(float(value)):,}'


@register.inclusion_tag('pesticides/includes/trend-chart.html')
def dairy_trend_chart(points, year=None):
    """
    CADD's mature dairy cows (solid) and other cattle (dashed) by year, marked where
    CADD's coverage grew. The same markup as the emissions trend;
    js/pesticides/charts.js draws the second series and the marker.
    """
    rows = sorted(points, key=lambda row: row['year'])
    years = [row['year'] for row in rows]
    marker = None
    if years and years[0] < dairies.COVERAGE_CHANGE_YEAR <= years[-1]:
        marker = {'x': dairies.COVERAGE_CHANGE_YEAR, 'label': 'More dairies tracked'}
    return {
        'chart_id': f'chart-{uuid.uuid4().hex[:8]}',
        'chart': {
            'type': 'line',
            'unit': 'head',
            'x': years,
            'y': [row['mature_cows'] for row in rows],
            'y2': [row['other_cattle'] for row in rows],
            'labels': ['mature dairy cows', 'other cattle'],
            'marker': marker,
            'selected': year if year in years else None,
        },
        'has_data': bool(rows),
        'title': 'Mature dairy cows (solid) and other cattle (dashed) by year',
        'sentence': '',
        'first_year': years[0] if years else None,
        'last_year': years[-1] if years else None,
    }


@register.inclusion_tag('pesticides/includes/trend-chart.html')
def dairy_emissions_chart(points, pollutant, year=None, place=None):
    """
    CARB's dairy cattle emissions by year (dairies.emissions_trend), the
    readout adding each year's share of `place`'s all-sources total (the
    covered counties when there's no place). Nothing for a pollutant CARB
    doesn't report for dairy cattle: emissions_trend is [] for those.
    """
    rows = sorted(points, key=lambda row: row['year'])
    years = [row['year'] for row in rows]
    place = place or 'the covered counties'
    since = dairies.flat_since(rows)
    return {
        'chart_id': f'chart-{uuid.uuid4().hex[:8]}',
        'chart': {
            'type': 'line',
            'unit': 'tons',
            'x': years,
            'y': [row['value'] for row in rows],
            'notes': [
                f"{percent(row['share'])} of {place} {pollutant.label}" if row['share'] is not None else ''
                for row in rows
            ],
            'selected': year if year in years else None,
        },
        'has_data': bool(rows),
        'title': f'Dairy cattle {pollutant.label}, CARB estimate',
        'sentence': '',
        'note': 'Animals and manure only: CARB counts feed and silage, dairies’ larger ROG source, separately. Years after 2017 are CARB projections'
        + (f'; its estimate is the same every year since {since}.' if since else '.'),
        'note_url': reverse('emissions:about') + '#dairies',
        'first_year': years[0] if years else None,
        'last_year': years[-1] if years else None,
    }


@register.inclusion_tag('pesticides/includes/trend-chart.html')
def digester_trend_chart(points, year=None):
    """Counted dairies with an operating digester by year (dairies.digester_trend); nothing when no year has one."""
    rows = sorted(points, key=lambda row: row['year'])
    years = [row['year'] for row in rows]
    return {
        'chart_id': f'chart-{uuid.uuid4().hex[:8]}',
        'chart': {
            'type': 'line',
            'unit': 'dairies',
            'whole': True,
            'x': years,
            'y': [row['digesters'] for row in rows],
            'labels': ['dairies with a digester'],
            'selected': year if year in years else None,
        },
        'has_data': any(row['digesters'] for row in rows),
        'title': 'Dairies with an operating digester',
        'sentence': '',
        'first_year': years[0] if years else None,
        'last_year': years[-1] if years else None,
    }


# The sectors stack's colors, largest first, then "All other sectors" in gray.
STACK_COLORS = ['#08519c', '#3182bd', '#6baed6', '#fd8d3c', '#a1d99b']
STACK_OTHER = '#c8d1da'


@register.inclusion_tag('pesticides/includes/trend-chart.html')
def sector_stack_chart(stack, pollutant, year=None, heading=None, height=None):
    """
    Each year's emissions split by sector as shares, a 100% stacked bar per
    year (stats.sector_stack): the largest few sectors, then the rest
    together, so the mix behind the trend above shows. Drawn by charts.js's
    'stack' type; nothing for a weighted toxic (a share has no sum to split)
    or too little history.
    """
    if not stack or pollutant.weighted:
        return {'has_data': False}
    series = [
        {'label': row['label'], 'values': [pollutant.display(value) or 0 for value in row['values']],
         'color': STACK_OTHER if row['sector'] == 'other' else STACK_COLORS[i % len(STACK_COLORS)]}
        for i, row in enumerate(stack['series'])
    ]
    return {
        'chart_id': f'chart-{uuid.uuid4().hex[:8]}',
        'chart': {
            'type': 'stack',
            'unit': pollutant.unit,
            'x': stack['years'],
            'series': series,
            'selected': year if year in stack['years'] else None,
            'height': height,
        },
        'has_data': True,
        'heading': heading,
        'title': f'{pollutant.label} by sector, share of each year (%)',
        'sentence': '',
        'legend': series,
        'first_year': stack['years'][0],
        'last_year': stack['years'][-1],
    }


@register.inclusion_tag('pesticides/includes/trend-chart.html')
def context_share_chart(points, pollutant, year=None, heading=None, height=None):
    """
    Permitted facilities' share of CARB's all-sources estimate by year
    (stats.county_context_trend), a percent line; the readout gives both
    tonnages. Nothing without CEPAM years.
    """
    rows = sorted(points or [], key=lambda row: row['year'])
    years = [row['year'] for row in rows]
    return {
        'chart_id': f'chart-{uuid.uuid4().hex[:8]}',
        'chart': {
            'type': 'line',
            'unit': '%',
            'x': years,
            'y': [round(row['share'] * 100, 2) for row in rows],
            'notes': [f"{row['facilities']:,.0f} of {row['total']:,.0f} tons" for row in rows],
            'selected': year if year in years else None,
            'height': height,
        },
        'has_data': len(rows) > 1,
        'heading': heading,
        'title': f"Permitted facilities' share of all {pollutant.label} sources (%)",
        'sentence': '',
        'note': f"CARB's all-sources estimate after {cepam.BASE_YEAR} is projected from its {cepam.BASE_YEAR} inventory, so changes since then are mostly the facilities' own.",
        'first_year': years[0] if years else None,
        'last_year': years[-1] if years else None,
    }


@register.inclusion_tag('pesticides/includes/trend-chart.html')
def well_spud_chart(points, total=None, heading=None):
    """
    Current wells by the year drilling began (wells.spud_by_year), a line of
    whole counts: the one history CalGEM's snapshot carries. Nothing without one.
    """
    rows = sorted(points, key=lambda row: row['year'])
    years = [row['year'] for row in rows]
    known = sum(row['value'] for row in rows)
    # CalGEM leaves about half its wells' spud dates blank; say how many the line covers.
    note = f'{known:,} of these {total:,} wells have a recorded spud date. ' if total else ''
    note += "Wells plugged since aren't in CalGEM's current list, so earlier years undercount what was drilled."
    return {
        'chart_id': f'chart-{uuid.uuid4().hex[:8]}',
        'chart': {
            'type': 'line',
            'unit': 'wells',
            'whole': True,
            'x': years,
            'y': [row['value'] for row in rows],
            'labels': ['wells drilled'],
            'selected': None,
        },
        'has_data': any(row['value'] for row in rows),
        'heading': heading,
        'title': 'Current wells by the year drilling began',
        'sentence': '',
        'note': note,
        'first_year': years[0] if years else None,
        'last_year': years[-1] if years else None,
    }


@register.simple_tag
def sparkline(points, width=100, height=24):
    """A tiny inline SVG trend line; '' with fewer than two points."""
    values = [row['value'] for row in sorted(points, key=lambda row: row['year'])]
    if len(values) < 2:
        return ''
    top = max(values) or 1
    step = width / (len(values) - 1)
    coords = ' '.join(
        f'{i * step:.1f},{height - 2 - (value / top) * (height - 4):.1f}'
        for i, value in enumerate(values)
    )
    return format_html(
        '<svg class="sparkline" viewBox="0 0 {w} {h}" width="{w}" height="{h}" aria-hidden="true">'
        '<polyline points="{coords}"/></svg>',
        w=width, h=height, coords=coords,
    )
