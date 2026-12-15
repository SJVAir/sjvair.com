"""
A colour scale for each Healthy Places Index field. Three templates:
percentile (every field with a percentile), share (percent context fields,
0-1 values) and population (`hpi-population`). Level keys are permanent.
"""
from django.utils.translation import gettext_lazy as _

from camp.utils.scales import Scale, ScaleLevel

from .fields import HPI_FIELDS, TEXTS, HPIField

SOURCE = {
    'name': 'California Healthy Places Index 3.0 (Public Health Alliance of Southern California)',
    'url': 'https://www.healthyplacesindex.org/',
}

# Percentile: ColorBrewer YlGnBu; share and population: Purples
_PERCENTILE_COLORS = ('#ffffcc', '#a1dab4', '#41b6c4', '#2c7fb8', '#253494')
_PURPLES = ('#f2f0f7', '#cbc9e2', '#9e9ac8', '#756bb1', '#54278f')

# Outline for the least healthy quarter of tracts: ColorBrewer RdPu; at least 3:1 contrast on
# light and dark map backgrounds
_OUTLINE_COLOR = '#dd3497'

_FIFTHS = (0, 0.2, 0.4, 0.6, 0.8, None)
_FIFTH_KEYS = ('0-20', '20-40', '40-60', '60-80', '80-100')

_PERCENTILE_LABELS = (
    _('Healthier than 0–20% of California tracts'),
    _('Healthier than 20–40% of California tracts'),
    _('Healthier than 40–60% of California tracts'),
    _('Healthier than 60–80% of California tracts'),
    _('Healthier than 80–100% of California tracts'),
)
_SHARE_LABELS = (
    _('0–20% of residents'),
    _('20–40% of residents'),
    _('40–60% of residents'),
    _('60–80% of residents'),
    _('80–100% of residents'),
)

_POPULATION_BOUNDS = (0, 2500, 4000, 5500, 7000, None)
_POPULATION_KEYS = ('0-2500', '2500-4000', '4000-5500', '5500-7000', '7000+')
_POPULATION_LABELS = (
    _('Under 2,500 people'),
    _('2,500–4,000 people'),
    _('4,000–5,500 people'),
    _('5,500–7,000 people'),
    _('7,000 or more people'),
)


def _levels(keys, labels, colors, bounds):
    return tuple(
        ScaleLevel(
            key=key, label=label, color=color, tier=None,
            description='', guidance='', min=bounds[i], max=bounds[i + 1],
        )
        for i, (key, label, color) in enumerate(zip(keys, labels, colors))
    )


def get_hpi_scale(field: HPIField) -> Scale:
    if field.percentile:
        units = 'percentile'
        levels = _levels(_FIFTH_KEYS, _PERCENTILE_LABELS, _PERCENTILE_COLORS, _FIFTHS)
    elif field.id == 'hpi-population':
        units = 'people'
        levels = _levels(_POPULATION_KEYS, _POPULATION_LABELS, _PURPLES, _POPULATION_BOUNDS)
    else:
        units = '%'
        levels = _levels(_FIFTH_KEYS, _SHARE_LABELS, _PURPLES, _FIFTHS)
    return Scale(
        id=field.id, label=field.label, units=units, kind='range',
        levels=levels, source=SOURCE,
    )


def get_hpi_scales() -> dict[str, Scale]:
    return {f.id: get_hpi_scale(f) for f in HPI_FIELDS}


def get_hpi_outline_scale() -> Scale:
    """One level, drawn as an outline around the least healthy 25% of tracts."""
    label = TEXTS['quartile'][1]
    return Scale(
        id='hpi-outline', label=label, units='', kind='category', source=SOURCE,
        levels=(
            ScaleLevel(
                key='least-healthy', label=label, color=_OUTLINE_COLOR, tier=None,
                value=1, opacity=0,
            ),
        ),
    )
