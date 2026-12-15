"""The pollutants the explorer can show: the criteria pollutants, ammonia (a precursor), the three weighted toxics measures, and (from the database) every toxic CARB reports."""

from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class Pollutant:
    key: str                 # picker key: an EmissionsRecord field, 'cancer' / 'chronic' / 'acute', or a ToxicPollutant slug
    label: str                # short, for pickers and column headers
    name: str                 # spelled out
    toxic: bool = False
    weight_field: str = ''    # 'cancer_weight', 'chronic_weight' or 'acute_weight' for the weighted measures
    pollutant_id: Optional[int] = None  # ToxicPollutant pk for one toxic
    carb_id: str = ''  # a precursor CARB delivers in its toxics feed (ammonia): read from ToxicEmission, shown in tons

    @property
    def weighted(self):
        return bool(self.weight_field)

    @property
    def precursor(self):
        return bool(self.carb_id)

    @property
    def slug(self):
        return self.key

    @property
    def unit(self):
        """
        'tons' (criteria, CEIDARS tons/yr), 'lbs' (one toxic, CARB's lbs/yr),
        or 'share' (a weighted measure: the facility's, area's or scope's
        fraction of the Valley's weighted total that year -- it has no unit a
        person can read, so it's never shown raw).
        """
        if self.weighted:
            return 'share'
        return 'lbs' if self.toxic else 'tons'

    @property
    def unit_label(self):
        return {'tons': 'tons/yr', 'lbs': 'lbs/yr', 'share': 'share of Valley total'}[self.unit]

    def display(self, value):
        """The stored value in its display unit -- a passthrough (values are already tons, lbs or a share)."""
        return None if value is None else float(value)


PM25 = Pollutant('pm25', 'PM2.5', 'Fine particulate matter under 2.5 microns')

CRITERIA = [
    PM25,
    Pollutant('nox', 'NOx', 'Nitrogen oxides'),
    Pollutant('rog', 'ROG', 'Reactive organic gases'),
    Pollutant('pm', 'Total PM', 'Total particulate matter'),
    Pollutant('pm10', 'PM10', 'Particulate matter under 10 microns'),
    Pollutant('sox', 'SOx', 'Sulfur oxides'),
    Pollutant('co', 'CO', 'Carbon monoxide'),
    Pollutant('tog', 'TOG', 'Total organic gases'),
]

LBS_PER_TON = 2000.0

# Ammonia: a PM2.5 precursor (winter ammonium nitrate), not a toxic. CARB
# delivers it in the toxics feed (ToxicEmission, kind 'precursor', CARB id
# 7664417); the explorer shows it beside the criteria pollutants, in tons/yr.
NH3 = Pollutant('nh3', 'NH3', 'Ammonia', carb_id='7664417')
PRECURSORS = [NH3]

# The three toxicity-weighted measures (pounds × OEHHA potency, CARB's method;
# see models.ToxicPollutant.set_weights). Shown as a share of the Valley
# total, never as a number with a unit.
CANCER = Pollutant('cancer', 'Cancer-weighted', 'Cancer-weighted toxics (relative)', toxic=True, weight_field='cancer_weight')
CHRONIC = Pollutant('chronic', 'Hazard-weighted', 'Non-cancer hazard-weighted toxics (relative)', toxic=True, weight_field='chronic_weight')
ACUTE = Pollutant('acute', 'Acute-weighted', 'Acute hazard-weighted toxics (relative)', toxic=True, weight_field='acute_weight')
WEIGHTED = [CANCER, CHRONIC, ACUTE]

POLLUTANTS = {pollutant.key: pollutant for pollutant in CRITERIA + PRECURSORS + WEIGHTED}
# PM2.5 is the explorer's default, NOx while a year has no PM2.5 estimates yet (stats.default_criteria).
DEFAULT_CRITERIA = 'pm25'
DEFAULT_CRITERIA_FALLBACK = 'nox'
DEFAULT_TOXIC = 'cancer'

# The ten toxics the explorer used to store as columns, by their old picker
# key; old links resolve (and redirect) to the pollutant's slug.
LEGACY_TOXIC_KEYS = {
    'acetaldehyde': '75070', 'benzene': '71432', 'butadiene': '106990', 'carbon_tetrachloride': '56235',
    'chromium_hexavalent': '18540299', 'dichlorobenzene': '106467', 'formaldehyde': '50000',
    'methylene_chloride': '75092', 'naphthalene': '91203', 'perchloroethylene': '127184',
}


def get_pollutant(key):
    """The criteria pollutant for `key`, else the default. Toxics resolve in stats.resolve_toxic (they live in the database)."""
    pollutant = POLLUTANTS.get(key)
    if pollutant is not None and not pollutant.toxic:
        return pollutant
    return POLLUTANTS[DEFAULT_CRITERIA]


def toxic_pollutant(row):
    """A Pollutant for one ToxicPollutant row (or a values() dict with pk, slug, name)."""
    if isinstance(row, dict):
        return Pollutant(row['slug'], row['name'], row['name'], toxic=True, pollutant_id=row['pk'])
    return Pollutant(row.slug, row.name, row.name, toxic=True, pollutant_id=row.pk)
