from django.utils.translation import gettext_lazy as _

from camp.apps.entries import models as entry_models
from camp.utils.scales import Scale, ScaleLevel

DEWPOINT_SOURCE = {
    'name': 'National Weather Service (La Crosse, WI): Dew Point vs Humidity',
    'url': 'https://www.weather.gov/arx/why_dewpoint_vs_humidity',
}

BEAUFORT_SOURCE = {
    'name': 'National Weather Service (Miami, FL): Beaufort Wind Scale',
    'url': 'https://www.weather.gov/mfl/beaufort',
}

WEATHER_NOTES = {
    'siting': {
        'key': 'siting',
        'text': _(
            'Measured 2 m above irrigated grass at agricultural weather stations, '
            'so readings can run cooler and more humid than nearby streets.'
        ),
        'applies_to': ['temperature', 'humidity', 'dewpoint'],
    },
}

# (key, label, min, max, color, description); half-open: min <= value < max
_TEMPERATURE = [
    ('freezing', _('Freezing'), None, 32, '#4c6edb', _('Below freezing; ice and frost are likely.')),
    ('cold', _('Cold'), 32, 50, '#6fa8dc', _('Cold enough to need a warm coat.')),
    ('cool', _('Cool'), 50, 65, '#8fd3c7', _('Cool; a light jacket is comfortable.')),
    ('mild', _('Mild'), 65, 80, '#a6d96a', _('Mild and comfortable for most people.')),
    ('warm', _('Warm'), 80, 90, '#fee08b', _('Warm; pleasant in the shade, hot in the sun.')),
    ('hot', _('Hot'), 90, 100, '#fdae61', _('Hot; drink water and limit time in the sun.')),
    ('very-hot', _('Very hot'), 100, 110, '#f46d43', _('Very hot; heat illness is a risk with exertion.')),
    ('extreme-heat', _('Extreme heat'), 110, None, '#a50026', _('Dangerous heat; avoid time outdoors.')),
]

_HUMIDITY = [
    ('very-dry', _('Very dry'), 0, 20, '#a6611a', _('Very dry air; skin and throat may feel dry.')),
    ('dry', _('Dry'), 20, 40, '#dfc27d', _('Dry air, though usually comfortable.')),
    ('comfortable', _('Comfortable'), 40, 60, '#cfe3d4', _('A comfortable level for most people.')),
    ('humid', _('Humid'), 60, 80, '#80cdc1', _('Humid; the air feels damp.')),
    ('very-humid', _('Very humid'), 80, None, '#016c5f', _('Very humid; the air feels heavy and sweat dries slowly.')),
]

# The 55 and 65 cuts and the sticky and oppressive wording follow the NWS page. The 40 split
# between very dry and comfortable is SJVAir's own subdivision of the NWS "dry and comfortable"
# band, so those two descriptions are SJVAir's own words.
_DEWPOINT = [
    ('very-dry', _('Very dry'), None, 40, '#dfc27d', _('Very dry air; there is little moisture in the air.')),
    ('comfortable', _('Comfortable'), 40, 55, '#80cdc1', _('Comfortable; the air feels pleasant.')),
    ('sticky', _('Sticky'), 55, 65, '#35978f', _('Muggy; most people notice the moisture.')),
    ('oppressive', _('Oppressive'), 65, None, '#01665e', _('Lots of moisture in the air; oppressive.')),
]

# Beaufort force 0-5 as separate steps; `strong` groups forces 6-7, `gale` is force 8 and up.
_WINDSPEED = [
    ('calm', _('Calm'), 0, 1, '#d9d9d9', _('Smoke rises straight up.')),
    ('light-air', _('Light air'), 1, 4, '#cbc9e2', _('Smoke drifts; leaves barely move.')),
    ('light-breeze', _('Light breeze'), 4, 8, '#bcbddc', _('You can feel wind on your face; leaves rustle.')),
    ('gentle-breeze', _('Gentle breeze'), 8, 13, '#9e9ac8', _('Leaves and small twigs move constantly.')),
    ('moderate-breeze', _('Moderate breeze'), 13, 19, '#807dba', _('Dust and loose paper blow around; small branches move.')),
    ('fresh-breeze', _('Fresh breeze'), 19, 25, '#6a51a3', _('Small trees sway.')),
    ('strong', _('Strong'), 25, 39, '#54278f', _('Large branches and whole trees move; walking into the wind is hard.')),
    ('gale', _('Gale'), 39, None, '#3f007d', _('Twigs break off trees; walking against the wind is very difficult.')),
]

# Bands for a day's total.
_PRECIPITATION = [
    ('none', _('None'), 0, 0.01, '#d9d9d9', _('No measurable rain in a day (since midnight).')),
    ('light', _('Light'), 0.01, 0.10, '#c6dbef', _('Light rain or drizzle in a day (since midnight).')),
    ('moderate', _('Moderate'), 0.10, 0.50, '#6baed6', _('A steady rain in a day (since midnight).')),
    ('heavy', _('Heavy'), 0.50, 1.00, '#2171b5', _('Heavy rain in a day (since midnight); puddles and runoff.')),
    ('very-heavy', _('Very heavy'), 1.00, None, '#08306b', _('Very heavy rain in a day (since midnight); flooding is possible.')),
]

# (entry model, levels, source)
_SCALES = [
    (entry_models.Temperature, _TEMPERATURE, None),
    (entry_models.Humidity, _HUMIDITY, None),
    (entry_models.DewPoint, _DEWPOINT, DEWPOINT_SOURCE),
    (entry_models.WindSpeed, _WINDSPEED, BEAUFORT_SOURCE),
    (entry_models.Precipitation, _PRECIPITATION, None),
]


def get_weather_scales():
    return [
        Scale(
            id=model.entry_type,
            label=model.label,
            units=model.units,
            kind='range',
            source=source,
            levels=tuple(
                ScaleLevel(
                    key=key,
                    label=label,
                    color=color,
                    tier=None,
                    description=description,
                    min=low,
                    max=high,
                )
                for key, label, low, high, color, description in levels
            ),
        )
        for model, levels, source in _SCALES
    ]
