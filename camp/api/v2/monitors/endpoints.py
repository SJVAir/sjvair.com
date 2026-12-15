from datetime import datetime, timedelta

import csv

import pandas as pd

from resticus import generics, http
from resticus.iterators import iterdict
from resticus.views import Endpoint

from django import forms
from django.conf import settings
from django.contrib.gis.db.models.functions import Distance
from django.db.models import Exists, OuterRef, Q
from django.http import Http404, HttpResponse, StreamingHttpResponse
from django.utils import timezone, translation
from django.utils.decorators import method_decorator
from django.utils.functional import cached_property
from django.views.decorators.csrf import csrf_exempt

from camp.apps.alerts.evaluator import AlertEvaluator
from camp.apps.calibrations.signals import defaults_version
from camp.apps.calibrations.utils import resolve_default_calibration
from camp.apps.entries.guidelines import school_guidelines_json
from camp.apps.entries.models import BaseEntry, PM25
from camp.apps.entries.stages import STAGE_DESCRIPTIONS, Stage
from camp.apps.entries.tasks import data_export
from camp.apps.entries.utils import get_entry_model_by_name
from camp.apps.monitors.cimis.scales import WEATHER_NOTES, get_weather_scales
from camp.apps.monitors.models import LatestEntry, Monitor
from camp.utils.forms import LatLonForm
from camp.utils.datetime import make_aware
from camp.utils.views import CachedEndpointMixin

from .filters import MonitorFilter, get_entry_filterset
from .forms import EntryExportForm, MonitorAtForm
from .serializers import EntrySerializer, MonitorSerializer
from ..endpoints import CSVExport, FormEndpoint


class MonitorMixin:
    model = Monitor
    serializer_class = MonitorSerializer

    def get_queryset(self):
        queryset = (super()
            .get_queryset()
            .select_related('health', 'airgradient__place')
            .with_last_entry_timestamp()
        )

        return queryset

    def get_object(self):
        return self.request.monitor


class EntryTypeMixin:
    @cached_property
    def entry_model(self):
        EntryModel = get_entry_model_by_name(self.kwargs['entry_type'])
        if EntryModel is None:
            raise Http404(f'"{self.kwargs["entry_type"]}" is not a valid entry type')
        return EntryModel


class EntryMixin(EntryTypeMixin):
    serializer_class = EntrySerializer
    streaming = True

    def get_queryset(self):
        queryset = self.entry_model.objects.all()
        if hasattr(self.request, 'monitor'):
            queryset = queryset.filter(monitor_id=self.request.monitor.pk)
        return queryset

    def get_filter_class(self):
        return get_entry_filterset(self.entry_model)

    def filter_queryset(self, queryset):
        FilterClass = self.get_filter_class()
        if FilterClass is not None:
            filter = FilterClass(self.request.GET, queryset=queryset, monitor=self.request.monitor)
            return filter.qs
        return queryset


class DatasetParamMixin:
    """
    `?dataset=`: absent or `air-quality` (the default), or a value of
    settings.MONITOR_OPT_IN_TYPES. List it before CachedEndpointMixin, so an
    unknown value is rejected ahead of the cache.
    """

    def get(self, request, *args, **kwargs):
        # Validated ahead of the cache so an error is never stored or served as data.
        dataset = request.GET.get('dataset')
        if dataset is not None and dataset not in self.get_datasets():
            response = http.Http400({'error': f'Unknown dataset: {dataset}.'})
            response['Cache-Control'] = 'no-cache'
            return response
        return super().get(request, *args, **kwargs)

    def get_datasets(self):
        return {'air-quality', *settings.MONITOR_OPT_IN_TYPES.values()}

    def get_dataset(self):
        return self.request.GET.get('dataset', 'air-quality')

    def get_cache_key_params(self):
        # ?dataset=air-quality is the default list (the catalog links it), so
        # it reads the same prewarmed entry as the bare URL.
        params = super().get_cache_key_params()
        if params.get('dataset') == 'air-quality':
            params.pop('dataset')
        return params


class MonitorList(DatasetParamMixin, CachedEndpointMixin, MonitorMixin, generics.ListEndpoint):
    """List all air quality monitors."""

    cache_refresh = True
    cache_refresh_name = 'api:v2:monitors:monitor-list'
    cache_encoded = True
    cache_key_version = 1  # entries are encoded bytes, not data
    cache_timeout = 90

    filter_class = MonitorFilter
    paginate = False
    streaming = True

    def get_queryset(self):
        queryset = super().get_queryset()
        dataset = self.request.GET.get('dataset')
        if dataset in settings.MONITOR_OPT_IN_TYPES.values():
            lookup = Q()
            for subclass in Monitor.get_opt_in_subclasses(dataset):
                lookup |= Q(**subclass.type_queryset_filter())
            # An empty Q() filters nothing: a dataset with no registered type lists none.
            if not lookup:
                return queryset.none()
            queryset = queryset.filter(is_hidden=False).filter(lookup)
        else:
            queryset = queryset.get_public()

        # ?region=<sqid>, repeatable: monitors in any of them. An unknown id is a 404
        # (never cached); blank values are ignored.
        region_ids = [value for value in self.request.GET.getlist('region') if value.strip()]
        if region_ids:
            queryset = queryset.scope_to(region_ids=region_ids)
        return queryset


class MonitorMetaPayload(Endpoint):
    """Builds the monitors/meta/ payload; MonitorMetaEndpoint caches it."""

    def get_default_pollutant(self):
        display = settings.DEFAULT_POLLUTANT
        valid = [E.entry_type for E in BaseEntry.get_subclasses()]
        if display in valid:
            return display
        return 'pm25'

    def get_monitors(self, published, stored):
        payload = {}

        monitor_subclasses = sorted(Monitor.get_enabled_subclasses(), key=lambda c: c.monitor_type)
        for monitor_model in monitor_subclasses:
            payload[monitor_model.monitor_type] = {
                'label': monitor_model._meta.verbose_name,
                'type': monitor_model.monitor_type,
                'group': getattr(monitor_model.get_grade_group(), 'value', None),
                'expected_interval': getattr(monitor_model, 'EXPECTED_INTERVAL', None),
                'entries': {},
            }

            config_items = sorted(monitor_model.ENTRY_CONFIG.items(), key=lambda i: i[0].entry_type)
            for entry_model, config in config_items:
                payload[monitor_model.monitor_type]['entries'][entry_model.entry_type] = {
                    'sensors': config.get('sensors'),
                    'published': (monitor_model.monitor_type, entry_model.entry_type) in published,
                    'allowed_stages': config.get('allowed_stages', []),
                    'default_stage': monitor_model.get_default_stage(entry_model),
                    'default_calibration': resolve_default_calibration(
                        monitor_model, entry_model,
                        stored.get((monitor_model.monitor_type, entry_model.entry_type)),
                    ),
                    'processors': {
                        stage: sorted([proc.name for proc in processors])
                        for stage, processors
                        in config.get('processors', {}).items()
                    },
                    'alerts': self.get_alerts(monitor_model, entry_model),
                }
        return payload

    def get_alerts(self, monitor_model, entry_model):
        """The series the SMS alert run evaluates for this pair, or None."""
        config = monitor_model.alertable_entry_types.get(entry_model)
        if config is None:
            return None
        lookup, expected_interval = AlertEvaluator.split_config(config)
        processor = lookup.get('processor')
        stage = lookup.get('stage')
        return {
            'window': f'{int(AlertEvaluator.WINDOW.total_seconds() // 60)} min',
            'min_coverage': AlertEvaluator.MIN_COVERAGE,
            'stage': getattr(stage, 'value', stage),
            'processor': processor.name if processor else None,
            'expected_interval': expected_interval,
        }

    def get_scale(self, entry_model):
        if entry_model.Levels is None:
            return None
        scale = entry_model.Levels.to_scale(
            id=entry_model.entry_type,
            label=entry_model.label,
            units=entry_model.units or '',
        )
        return scale.to_json()

    def get_monitor_groups(self):
        return {
            group.value: {
                'key': group.value,
                'label': str(group.label),
                'order': order,
            }
            for order, group in enumerate(Monitor.GradeGroup)
        }

    def get_stages(self):
        return {
            stage.value: {
                'key': stage.value,
                'label': str(stage.label),
                'description': STAGE_DESCRIPTIONS[stage],
            }
            for stage in Stage
        }

    def get_processors(self):
        processors = {}
        for monitor_model in Monitor.get_enabled_subclasses():
            for config in monitor_model.ENTRY_CONFIG.values():
                for stage_processors in config.get('processors', {}).values():
                    for proc in stage_processors:
                        processors[proc.name] = {
                            'key': proc.name,
                            'label': getattr(proc, 'label', '') or proc.name,
                            'description': getattr(proc, 'description', ''),
                        }
        return dict(sorted(processors.items()))

    def get_entries(self, request):
        school_guidelines = school_guidelines_json(request)
        payload = {}
        for entry_model in BaseEntry.get_subclasses():
            payload[entry_model.entry_type] = {
                'label': entry_model.label,
                'type': entry_model.entry_type,
                'units': entry_model.units,
                'description': str(entry_model.description) if entry_model.description is not None else None,
                'epa_aqs_code': entry_model.epa_aqs_code,
                'scale': self.get_scale(entry_model),
                'school_guidelines': school_guidelines if entry_model.entry_type == 'pm25' else None,
                'fields': ['timestamp', 'sensor', 'stage', 'processor'] + entry_model.declared_field_names,
            }
        return payload

    def get(self, request, *args, **kwargs):
        from camp.apps.calibrations.models import DefaultCalibration
        # One read of the table: the published pairs and each pair's
        # stored calibration (resolved per pair in get_monitors).
        stored = {
            (monitor_type, entry_type): calibration
            for monitor_type, entry_type, calibration
            in DefaultCalibration.objects.values_list('monitor_type', 'entry_type', 'calibration')
        }
        published = set(stored)
        return {'data': {
            'default_pollutant': self.get_default_pollutant(),
            'available_pollutants': DefaultCalibration.objects.available_pollutants(published),
            'monitor_groups': self.get_monitor_groups(),
            'monitors': self.get_monitors(published, stored),
            'entries': self.get_entries(request),
            'stages': self.get_stages(),
            'processors': self.get_processors(),
        }}


class MonitorMetaEndpoint(CachedEndpointMixin, MonitorMetaPayload):
    """
    Metadata describing all monitor types and entry types supported by the API.

    Every widget page load reads this, so it is cached on the server for a day
    and in browsers for an hour. The server entry is per host (the school
    guidelines URL is absolute), per language, per deploy (COMMIT_HASH), per
    DEFAULT_POLLUTANT and per DefaultCalibration version, so a committed save
    or delete of a row retires it. The query string is ignored: the endpoint takes no parameters.
    """

    cache_timeout = 86400
    cache_key_version = 1
    cache_encoded = True
    cache_refresh = False

    def get_cache_key_params(self):
        return {
            'host': self.request.get_host(),
            'defaults': defaults_version(),
            'release': settings.COMMIT_HASH or '',
            'pollutant': settings.DEFAULT_POLLUTANT,
            # Labels and guidelines are lazy translations rendered per request.
            'lang': translation.get_language(),
        }

    def get(self, request, *args, **kwargs):
        response = super().get(request, *args, **kwargs)
        if response.status_code == 200:
            # Browsers and shared caches keep it an hour, so a DefaultCalibration
            # edit can show there up to an hour late (the server entry clears on
            # save). Accepted 2026-12-08: thousands of widget clients load this
            # on every page view, and the edits are rare.
            response['Cache-Control'] = 'public, max-age=3600'
        return response


class MonitorWeatherMeta(generics.Endpoint):
    """The weather scales and the note on how the stations measure."""

    def get(self, request, *args, **kwargs):
        scales = {s.id: s.to_json() for s in get_weather_scales()}
        response = http.Http200({'data': {'scales': scales, 'notes': WEATHER_NOTES}})
        response['Cache-Control'] = 'public, max-age=3600'
        return response


class MonitorDetail(CachedEndpointMixin, MonitorMixin, generics.DetailEndpoint):
    """Retrieve a single monitor by ID, including its latest sensor readings."""

    cache_timeout = 60
    cache_refresh = False

    lookup_field = 'pk'
    lookup_url_kwarg = 'monitor_id'
    serializer_class = MonitorSerializer

    def serialize(self, source, fields=None, include=None, exclude=None, fixup=None):
        include = [('latest', lambda monitor: monitor.get_latest_data())]
        return super().serialize(source, fields, include, exclude, fixup)


class EntryExportMixin:
    form_class = EntryExportForm

    def get(self, request, *args, **kwargs):
        return self.process_form(data=request.GET)

    def post(self, request, *args, **kwargs):
        return self.process_form(data=request.data)

    def form_valid(self, form):
        start_time, end_time = self.get_time_range(
            form.cleaned_data['start_date'],
            form.cleaned_data['end_date'],
        )

        scope = form.cleaned_data.get('scope') or form.Scope.RESOLVED
        df = self.get_dataframe(
            start_time=start_time,
            end_time=end_time,
            scope=scope,
        )
        return self.render(df=df, form=form, scope=scope)

    def get_dataframe(self, start_time, end_time, scope):
        scope_handler = {
            EntryExportForm.Scope.RESOLVED: self.request.monitor.get_resolved_entries,
            EntryExportForm.Scope.EXPANDED: self.request.monitor.get_expanded_entries
        }[scope]

        return scope_handler(
            start_time=start_time,
            end_time=end_time,
            entry_types=None, # Maybe add this to EntryExportForm later?
        )

    def get_time_range(self, start_date, end_date):
        start_time = make_aware(datetime.combine(start_date, datetime.min.time()))
        end_time = make_aware(datetime.combine(end_date + timedelta(days=1), datetime.min.time()))
        return start_time, end_time


class EntryExportJSON(EntryExportMixin, FormEndpoint):
    """Export a monitor's resolved entries as JSON for a given date range."""

    streaming = True

    def dataframe_to_records(self, df):
        if df is None or df.empty:
            return

        columns = df.columns.to_list()
        for ts, values in zip(df.index, df.itertuples(index=False, name=None)):
            record = {'timestamp': ts.isoformat()}
            for key, value in zip(columns, values):
                record[key] = None if pd.isna(value) else value
            yield record

    def render(self, df, form, scope):
        return {'data': self.dataframe_to_records(df) or []}


class EntryExportCSV(EntryExportMixin, FormEndpoint):
    """Export a monitor's resolved entries as a CSV download for a given date range."""
    response_content_type = 'text/csv'

    class Echo:
        def write(self, value):
            return value

    def get_filename(self, start_date, end_date, scope, **kwargs):
        bits = [
            'entries',
            self.request.monitor.slug,
            str(self.request.monitor.pk),
            start_date.strftime('%Y-%m-%d'),
            end_date.strftime('%Y-%m-%d'),
        ]

        if scope and scope != EntryExportForm.Scope.RESOLVED:
            bits.append(scope)

        return f'{"_".join(bits)}.csv'

    def dataframe_to_csv_rows(self, df):
        if df is None or df.empty:
            yield '' # Return an empty string
            return

        writer = csv.writer(self.Echo())
        columns = df.columns.to_list()
        yield writer.writerow(['timestamp', *columns])

        for ts, values in zip(df.index, df.itertuples(index=False, name=None)):
            row = [ts.isoformat(), *(
                '' if pd.isna(value) else value
                for value in values
            )]
            yield writer.writerow(row)

    def render(self, df, form, scope):
        filename = self.get_filename(**form.cleaned_data)
        rows = self.dataframe_to_csv_rows(df)
        headers = {'Content-Disposition': f'attachment; filename="{filename}"'}
        return StreamingHttpResponse(rows, content_type='text/csv', headers=headers)



class EntryExport(FormEndpoint):
    documented = False
    form_class = EntryExportForm
    login_required = True

    def get_email(self):
        if self.request.user.is_authenticated:
            return self.request.user.email or None
        return None

    def form_valid(self, form):
        email = self.get_email()
        task = data_export(self.request.monitor.pk, email=email, **form.cleaned_data)
        return http.JSONResponse({'task_id': str(task.id)}, status=202)


class ClosestMonitor(MonitorMixin, EntryTypeMixin, generics.ListEndpoint):
    """Return the three nearest active monitors to a given latitude/longitude that have recent data for the specified entry type."""

    form_class = LatLonForm
    serializer_class = MonitorSerializer
    paginate = False

    def get_queryset(self):
        form = self.get_form(self.request.GET)
        if not form.is_valid():
            return self.model.objects.none()

        # Everything up to the slice stays in SQL, so only the 3 nearest
        # monitors are ever loaded. Active is an EXISTS, not
        # get_active()'s join + DISTINCT: that join repeats each monitor once
        # per LatestEntry row, and the inflated row estimate pushed the plan
        # over Postgres' JIT threshold (~400 ms of JIT per request).
        cutoff = timezone.now() - timedelta(seconds=Monitor.LAST_ACTIVE_LIMIT)
        is_active = Exists(LatestEntry.objects.filter(monitor_id=OuterRef('pk'), timestamp__gte=cutoff))

        queryset = (self.model.objects
            .select_related('health', 'airgradient__place')
            .with_last_entry_timestamp()
            .filter(is_active)
            .get_public()
            .published_for(self.entry_model)
            .filter(location=Monitor.LOCATION.outside)
            .annotate_latest_entry(self.entry_model)
            .annotate(distance=Distance('position', form.point, spheroid=True))
            .order_by('distance', 'id')
        )
        # Apply filters (e.g. ?device=) before limiting to the 3 nearest:
        # filtering after the slice would wrongly exclude a matching monitor
        # just outside the raw top 3. Not using filter_class here
        # deliberately - the base ListModelMixin would call filter_queryset()
        # a second time after get_queryset() returns, on the evaluated list.
        queryset = MonitorFilter(self.request.GET, queryset=queryset).qs

        return queryset.attach_latest_entries(list(queryset[:3]), self.entry_model)

    def serialize(self, source, fields=None, include=None, exclude=None, fixup=None):
        entry_type = self.entry_model.entry_type
        include = [
            # Active for this entry type: a monitor whose PM2.5 stopped while
            # its O3 keeps arriving is inactive for PM2.5.
            ('is_active', lambda monitor: monitor.latest_entry is not None and monitor.latest_entry.is_recent),
            ('distance', lambda monitor: monitor.distance.ft),
            ('latest', lambda monitor: EntrySerializer(getattr(monitor, f'latest_{entry_type}')).serialize()),
        ]
        return super().serialize(source, fields, include, exclude, fixup)


class CurrentData(DatasetParamMixin, CachedEndpointMixin, MonitorMixin, EntryTypeMixin, generics.ListEndpoint):
    """
    List monitors with recent data for the specified entry type, health-gated on PM2.5 only on the
    default path. Suitable for map display.

    `?dataset=` picks the monitors: absent or `air-quality` (the default) lists the public
    monitors that publish the entry type; an opt-in dataset (a value of
    settings.MONITOR_OPT_IN_TYPES, e.g. `weather`) lists that dataset's visible monitor types
    that record it, with their latest reading. Any other value is a 400.
    """

    cache_refresh = True
    cache_refresh_kwargs = [{'entry_type': E.entry_type} for E in BaseEntry.get_subclasses()]
    cache_refresh_name = 'api:v2:monitors:current-data'
    cache_encoded = True
    # 1: entries are encoded bytes, not data. 2: is_active is for the entry
    # type, and latest is the published reading (Monitor.choose_latest_entry).
    cache_key_version = 2
    cache_timeout = 90

    paginate = False
    serializer_class = MonitorSerializer
    streaming = True

    def get_queryset(self, *args, **kwargs):
        dataset = self.get_dataset()
        if dataset == 'air-quality':
            queryset = (super()
                .get_queryset(*args, **kwargs)
                .get_public()
                .published_for(self.entry_model)
                .filter(position__isnull=False)
            )
            # Health checks score the dual-channel PM2.5 sensors only, so
            # they don't gate other pollutants (e.g. a VOZbox's O3).
            return self._active_with_latest(queryset, healthy=self.entry_model is PM25)

        # An opt-in dataset: its monitor types that record this entry type,
        # with their latest reading (no published_for, no health gate).
        types = [
            subclass for subclass in Monitor.get_opt_in_subclasses(dataset)
            if self.entry_model in subclass.ENTRY_CONFIG
        ]
        if not types:
            return []

        lookup = Q()
        for subclass in types:
            lookup |= Q(**subclass.type_queryset_filter())
        queryset = (super()
            .get_queryset(*args, **kwargs)
            .filter(is_hidden=False)
            .filter(lookup)
            .filter(position__isnull=False)
        )
        return self._active_with_latest(queryset)

    def _active_with_latest(self, queryset, healthy=False):
        # Only monitors that are recently active. An EXISTS, not
        # get_active()'s join + DISTINCT: that join repeats each monitor once
        # per LatestEntry row, and the inflated row estimate pushed the plan
        # over Postgres' JIT threshold (~400-500 ms of JIT per run).
        cutoff = timezone.now() - timedelta(days=settings.MONITOR_ACTIVE_WINDOW_DAYS)
        queryset = queryset.filter(Exists(
            LatestEntry.objects.filter(monitor_id=OuterRef('pk'), timestamp__gte=cutoff)
        )).order_by('name', 'id')  # Meta.ordering, with the id tiebreak the DISTINCT's sort gave

        # ...and, when asked, recently healthy.
        if healthy:
            queryset = queryset.filter_healthy(
                hours=settings.MONITOR_HEALTHY_WINDOW_HOURS,
                threshold=settings.MONITOR_HEALTHY_THRESHOLD,
            )

        # Filter (e.g. ?device=) before with_latest_entry(), not via
        # filter_class - with_latest_entry() sets `latest_entry` by
        # mutating the fetched instances in place, and a .filter() call
        # afterward (which filter_class would trigger a second time, via
        # the base ListModelMixin) clones the queryset and silently loses
        # that in-memory state.
        queryset = MonitorFilter(self.request.GET, queryset=queryset).qs

        queryset = queryset.with_latest_entry(self.entry_model)
        return queryset

    def serialize(self, source, fields=None, include=None, exclude=None, fixup=None):
        include = [
            # Active for this entry type (see ClosestMonitor.serialize).
            ('is_active', lambda monitor: monitor.latest_entry is not None and monitor.latest_entry.is_recent),
            ('latest', lambda monitor: EntrySerializer(monitor.latest_entry).serialize()),
        ]
        return super().serialize(source, fields, include, exclude, fixup)


class MonitorsAt(MonitorMixin, EntryTypeMixin, generics.ListEndpoint):
    """Monitors with data as of a historical `timestamp`, like current/ but for a specific point in time.
    Optionally scope to one or more `region` ids (covered by any of their boundaries) or a `bbox`
    (`west,south,east,north`)."""

    form_class = MonitorAtForm
    paginate = False
    serializer_class = MonitorSerializer
    streaming = True

    def get_queryset(self, *args, **kwargs):
        form = self.get_form(self.request.GET)
        if not form.is_valid():
            return []

        timestamp = form.cleaned_data['timestamp']
        bbox = form.cleaned_data.get('bbox')

        queryset = (super()
            .get_queryset(*args, **kwargs)
            .get_public()
            .published_for(self.entry_model)
            .scope_to(region_ids=self.request.GET.getlist('region'), bbox=bbox)
        )

        # PM2.5-only, same reasoning as CurrentData.
        if self.entry_model is PM25:
            queryset = queryset.filter_healthy(
                hours=settings.MONITOR_HEALTHY_WINDOW_HOURS,
                threshold=settings.MONITOR_HEALTHY_THRESHOLD,
                as_of=timestamp,
            )

        # Filter (e.g. ?device=) before with_entry_as_of(), not via
        # filter_class - with_entry_as_of() returns a plain list (it
        # iterates the queryset and mutates each instance in place, no
        # longer a queryset at all), so a .filter() call afterward (which
        # filter_class would trigger a second time, via the base
        # ListModelMixin) would raise, not just lose data.
        queryset = MonitorFilter(self.request.GET, queryset=queryset).qs

        window_seconds = timedelta(days=settings.MONITOR_ACTIVE_WINDOW_DAYS).total_seconds()
        return queryset.with_entry_as_of(self.entry_model, timestamp, seconds=window_seconds)

    def serialize(self, source, fields=None, include=None, exclude=None, fixup=None):
        include = [('latest', lambda monitor: EntrySerializer(monitor.latest_entry).serialize())]
        return super().serialize(source, fields, include, exclude, fixup)


class CreateEntry(EntryMixin, generics.CreateEndpoint):
    documented = False
    form_class = forms.Form
    upload_not_allowed = 'Direct entry uploads are not allowed for this monitor.'

    @method_decorator(csrf_exempt)
    def dispatch(self, request, *args, **kwargs):
        if not self.request.monitor.ENTRY_UPLOAD_ENABLED:
            return http.Http403(self.upload_not_allowed)
        return super().dispatch(request, *args, **kwargs)

    def form_valid(self, form):
        created = self.request.monitor.handle_payload(self.request.data)

        results = []
        for entry in created:
            results.append(entry)
            results.extend(self.request.monitor.process_entry_pipeline(entry))

        return {'data': self.serialize(results)}

    def serialize(self, *args, **kwargs):
        kwargs['include'] = kwargs.get('include', []) + ['label']
        return super().serialize(*args, **kwargs)


class EntryList(EntryMixin, generics.ListEndpoint):
    """Paginated time-series entries for a monitor filtered by entry type (e.g. pm25, temperature)."""

    paginate = True
    page_size = 10080

    # TODO: make this more extensible in resticus.
    def filter_queryset(self, queryset):
        FilterClass = self.get_filter_class()
        if FilterClass is not None:
            filter = FilterClass(self.request.GET, queryset=queryset, monitor=self.request.monitor)
            return filter.qs
        return queryset


class EntryCSV(EntryMixin, CSVExport):
    """Download entries for a monitor as a CSV file."""

    streaming = True

    @cached_property
    def columns(self):
        fields = ['timestamp', 'sensor', 'stage', 'processor']
        for field in self.entry_model.declared_fields:
            fields.append(field.name)
        return fields

    def get_filename(self):
        filename = '_'.join(filter(bool, [
            'SJVAir',
            self.request.monitor.__class__.__name__,
            self.entry_model.__name__,
            self.request.GET.get('sensor'),
            str(self.request.monitor.pk),
            'export'
        ]))
        return f'{filename}.csv'

    def get_header_row(self):
        return self.columns

    def get_row(self, instance):
        serialized = self.serialize(instance)
        return [serialized.get(key, '') for key in self.columns]
