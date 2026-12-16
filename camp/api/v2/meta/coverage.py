"""
First and last dates of data behind GET /api/2.0/meta/coverage/.

Computed on request (the endpoint caches it), never by a background task or
a stored table, so every query here has to be cheap on production-sized
tables: per-monitor lookups go through the entry tables' (monitor, timestamp,
...) unique index, and nothing takes a table-wide MIN/MAX of an entry table
(those have only a BRIN index on timestamp). Dates are Pacific calendar dates.
"""
from datetime import date, datetime
from typing import Optional, TypedDict

from django.conf import settings
from django.db.models import Max, Min, OuterRef, Subquery
from django.utils import timezone

from camp.apps.calheatscore.models import CalHeatScore
from camp.apps.calibrations.models import DefaultCalibration
from camp.apps.emissions.models import EmissionsRecord, MethanePlume
from camp.apps.entries.fields import EntryTypeField
from camp.apps.forecasts.models import Forecast
from camp.apps.hms.models import Fire, Smoke
from camp.apps.monitors.cimis.models import CIMIS
from camp.apps.monitors.models import LatestEntry
from camp.apps.pesticides.models import PesticideNotice, PesticideUse
from camp.apps.summaries import selection
from camp.apps.summaries.models import BaseSummary, MonitorSummary, RegionSummary
from camp.apps.tempo.models import Granule

HOURLY = BaseSummary.Resolution.HOURLY


class Span(TypedDict):
    first: Optional[date]
    last: Optional[date]


class CoverageError(ValueError):
    """A request coverage can't answer; the message is the client-facing 400."""


def pacific_date(value):
    """A timestamp's Pacific calendar date; a date passes through."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return timezone.localtime(value, settings.DEFAULT_TIMEZONE).date()
    return value


def make_span(first, last) -> Span:
    return {'first': pacific_date(first), 'last': pacific_date(last)}


def min_max(queryset, field) -> Span:
    """MIN and MAX of one field in a single query."""
    result = queryset.aggregate(first=Min(field), last=Max(field))
    return make_span(result['first'], result['last'])


def combine(*spans) -> Span:
    """The span covering all of `spans`, ignoring empty ones."""
    firsts = [s['first'] for s in spans if s['first'] is not None]
    lasts = [s['last'] for s in spans if s['last'] is not None]
    return {'first': min(firsts, default=None), 'last': max(lasts, default=None)}


def entry_model(entry_type):
    return EntryTypeField.get_model_map()[entry_type]


def require_summarized(entry_type, message):
    if entry_model(entry_type) not in selection.region_summary_entry_models():
        raise CoverageError(message)


# ---------- Monitors and regions ----------

def published_processor(monitor, model):
    """
    The processor the map and dashboard show for this monitor's entry type,
    or None when the (monitor type, entry type) pair isn't published. A blank
    DefaultCalibration means the default stage's first processor, as in
    calibrations.utils.get_default_calibration (inlined to keep it one query).
    """
    calibration = (
        DefaultCalibration.objects
        .filter(monitor_type=monitor.monitor_type, entry_type=model.entry_type)
        .values_list('calibration', flat=True)
        .first()
    )
    if calibration is None or calibration:
        return calibration
    stage = monitor.get_default_stage(model)
    processors = monitor.ENTRY_CONFIG.get(model, {}).get('processors', {}).get(stage) or []
    return processors[0].name if processors else ''


def is_summarized(monitor, model, processor):
    """
    Whether hourly MonitorSummary rows exist for this processor's entries:
    only RAW (processor '') and CALIBRATED-stage processors are summarized
    (summaries.tasks.hourly_monitor_summaries), so e.g. PM25_FEM_Cleaner's
    CLEANED entries are not.
    """
    if not selection.is_summarized(monitor, model):
        return False
    if processor == '':
        return True
    for processors in monitor.ENTRY_CONFIG.get(model, {}).get('processors', {}).values():
        for cls in processors:
            if cls.name == processor:
                return getattr(cls, 'next_stage', None) == model.Stage.CALIBRATED
    return False


def latest_timestamp(queryset):
    return queryset.aggregate(value=Max('timestamp'))['value']


def first_timestamp(queryset):
    return queryset.aggregate(value=Min('timestamp'))['value']


def monitor_span(monitor, entry_type: str) -> Span:
    """
    At most three queries, each an index seek:

    - Published pair (counts only the DefaultCalibration processor's data):
      LatestEntry for that processor first, and nulls without anything
      further if there is none. `first` is the first hourly MonitorSummary
      for the processor (a seek on its unique index; the same "first
      summarized hour" as dataset-level coverage). A processor that isn't
      summarized (a CLEANED-stage one like PM25_FEM_Cleaner) takes MIN over
      its entries instead; never a MIN with a processor filter on a monitor
      that has no rows for that processor, since LatestEntry gates it.
    - Unpublished pair (any stage): MIN over the monitor's entries, i.e. its
      first index tuple; last from LatestEntry, else MAX (the last tuple).
    """
    model = entry_model(entry_type)
    entries = model.objects.filter(monitor_id=monitor.pk)
    latest = LatestEntry.objects.filter(monitor_id=monitor.pk, entry_type=entry_type)
    processor = published_processor(monitor, model)

    if processor is None:
        first = first_timestamp(entries)
        if first is None:
            return make_span(None, None)
        last = latest_timestamp(latest) or latest_timestamp(entries)
        return make_span(first, last)

    last = latest_timestamp(latest.filter(processor=processor))
    if last is None:
        return make_span(None, None)
    entries = entries.filter(processor=processor)
    if is_summarized(monitor, model, processor):
        summaries = MonitorSummary.objects.filter(
            monitor_id=monitor.pk, entry_type=entry_type,
            processor=processor, resolution=HOURLY,
        )
        # Before its first hourly summary runs, fall back to the entries
        # (bounded: LatestEntry says this processor has rows).
        first = first_timestamp(summaries) or first_timestamp(entries)
    else:
        first = first_timestamp(entries)
    return make_span(first, last)


def region_span(region, entry_type: str) -> Span:
    """Hourly RegionSummary rows, via the (region, entry_type, resolution, timestamp) index."""
    require_summarized(entry_type, f'{entry_type} has no region-level coverage; ask for a monitor.')
    return min_max(
        RegionSummary.objects.filter(region_id=region.pk, entry_type=entry_type, resolution=HOURLY),
        'timestamp',
    )


# ---------- Datasets ----------

def air_quality_span(entry_type):
    """
    Hourly MonitorSummary rows (the (resolution, timestamp) index) rather than
    the entry tables, so `first` is the first summarized hour.
    """
    if entry_type is None:
        entry_types = DefaultCalibration.objects.available_pollutants()
    else:
        require_summarized(entry_type, f'{entry_type} has no dataset-level coverage; ask for a monitor.')
        entry_types = [entry_type]
    return min_max(
        MonitorSummary.objects.filter(resolution=HOURLY, entry_type__in=entry_types),
        'timestamp',
    )


def weather_span(entry_type):
    """
    `first`: per CIMIS station, its earliest entry through the unique index
    (a correlated subquery, so one query for every station and entry type);
    `last`: the newest CIMIS LatestEntry.
    """
    models = [entry_model(entry_type)] if entry_type else list(CIMIS.ENTRY_CONFIG)
    firsts = CIMIS.objects.aggregate(**{
        model.entry_type: Min(Subquery(
            model.objects.filter(monitor_id=OuterRef('pk')).order_by('timestamp').values('timestamp')[:1]
        ))
        for model in models
    })
    last = LatestEntry.objects.filter(
        monitor_id__in=CIMIS.objects.values('pk'),
        entry_type__in=[model.entry_type for model in models],
    ).aggregate(value=Max('timestamp'))['value']
    first = min((v for v in firsts.values() if v is not None), default=None)
    return make_span(first, last)


def years_span(queryset) -> Span:
    """An annual table's years as whole calendar years."""
    result = queryset.aggregate(first=Min('year'), last=Max('year'))
    if result['first'] is None:
        return make_span(None, None)
    return make_span(date(result['first'], 1, 1), date(result['last'], 12, 31))


def emissions_span(entry_type):
    """
    Facility inventories by year (the (year, facility) index); methane plumes by
    observation. PM2.5 spans only the years with an estimate (CARB's, filled by
    the crawl), since a record without one holds no PM2.5.
    """
    spans = []
    if entry_type is None or entry_type.startswith('facility-'):
        records = EmissionsRecord.objects.all()
        if entry_type == 'facility-pm25':
            records = records.filter(pm25__isnull=False)
        spans.append(years_span(records))
    if entry_type is None or entry_type == 'methane-emission-rate':
        spans.append(min_max(MethanePlume.objects.all(), 'observed_at'))
    return combine(*spans)


def tempo_span(entry_type):
    """Granules, via the (product, timestamp) index when a product is given."""
    granules = Granule.objects.all()
    if entry_type is not None:
        granules = granules.filter(product=entry_type)
    return min_max(granules, 'timestamp')


DATASET_SPANS = {
    'air-quality': air_quality_span,
    'weather': weather_span,
    # Small table (tens of rows a day), no date index needed.
    'hms-smoke': lambda entry_type: min_max(Smoke.objects.all(), 'date'),
    'hms-fire': lambda entry_type: min_max(Fire.objects.all(), 'date'),
    'pesticide-use': lambda entry_type: min_max(PesticideUse.objects.all(), 'application_date'),
    'pesticide-notices': lambda entry_type: min_max(PesticideNotice.objects.all(), 'scheduled_application'),
    # Small table (one row per zone per day).
    'forecasts': lambda entry_type: min_max(Forecast.objects.all(), 'forecast_date'),
    'calheatscore': lambda entry_type: min_max(CalHeatScore.objects.all(), 'date'),
    # A static release: no date range.
    'calenviroscreen': lambda entry_type: make_span(None, None),
    'hpi': lambda entry_type: make_span(None, None),
    'emissions': emissions_span,
    'tempo': tempo_span,
}


def dataset_span(dataset_id: str, entry_type: Optional[str] = None) -> Span:
    return DATASET_SPANS[dataset_id](entry_type)
