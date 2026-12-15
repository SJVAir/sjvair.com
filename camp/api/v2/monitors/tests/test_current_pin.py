import hashlib

from contextlib import contextmanager

from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.contrib.gis.geos import Point
from django.core.cache import cache
from django.db import connection
from django.db.models import Exists, OuterRef
from django.test import RequestFactory, TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from resticus import generics

from camp.api.v2.monitors import endpoints
from camp.api.v2.monitors.endpoints import (
    CachedEndpointMixin, EntryTypeMixin, MonitorMixin, BaseEntry, PM25, LatestEntry,
    MonitorFilter, MonitorSerializer, EntrySerializer
)
from camp.apps.calibrations import processors
from camp.apps.calibrations.models import DefaultCalibration
from camp.apps.entries import models as entry_models
from camp.apps.monitors.cimis.models import CIMIS
from camp.apps.monitors.purpleair.models import PurpleAir
from camp.apps.monitors.vozbox.models import VOZBox
from camp.utils.test.helpers import create_hourly_data_for_monitor

current_data = endpoints.CurrentData.as_view()
factory = RequestFactory()


# Verbatim copy of endpoints.CurrentData as of b8f9d7f7 (endpoints.py last
# changed in ce450f4e), under another name.
class BaseCurrentData(CachedEndpointMixin, MonitorMixin, EntryTypeMixin, generics.ListEndpoint):
    """
    List monitors with recent, healthy data for the specified entry type. Suitable for map display.

    This is the pre-`dataset` default path of current/, frozen. It must only change
    deliberately, together with the default current/ output.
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
        queryset = (super()
            .get_queryset(*args, **kwargs)
            .get_public()
            .published_for(self.entry_model)
            .filter(position__isnull=False)
        )

        # Only monitors that are recently active. An EXISTS, not
        # get_active()'s join + DISTINCT: that join repeats each monitor once
        # per LatestEntry row, and the inflated row estimate pushed the plan
        # over Postgres' JIT threshold (~400-500 ms of JIT per run).
        cutoff = timezone.now() - timedelta(days=settings.MONITOR_ACTIVE_WINDOW_DAYS)
        queryset = queryset.filter(Exists(
            LatestEntry.objects.filter(monitor_id=OuterRef('pk'), timestamp__gte=cutoff)
        )).order_by('name', 'id')  # Meta.ordering, with the id tiebreak the DISTINCT's sort gave

        # ...and, for PM2.5, recently healthy. Health checks score the
        # dual-channel PM2.5 sensors only, so they don't gate other
        # pollutants (e.g. a VOZbox's O3).
        if self.entry_model is PM25:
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


# A copy that opts into prewarming would join the shared prewarm registry.
CachedEndpointMixin._registry.remove(BaseCurrentData)

ENTRY_TYPES = ('pm25', 'o3', 'temperature')
CASES = [(t, et) for t in (0, settings.MONITOR_HEALTHY_THRESHOLD) for et in ENTRY_TYPES]
BASE_KEY = 'camp.api.v2.monitors.endpoints.CurrentData|v:2|kw:'


def body(response):
    if response.streaming:
        return b''.join(response.streaming_content)
    return response.content


def fetch(view, entry_type, params=None):
    kwargs = {'entry_type': entry_type}
    url = reverse('api:v2:monitors:current-data', kwargs=kwargs)
    return view(factory.get(url, params or {}), **kwargs)


@override_settings(MONITOR_ENABLED_TYPES=[])
class CurrentPinTests(TestCase):
    fixtures = ['purple-air.yaml', 'default-calibrations.yaml']

    def setUp(self):
        cache.clear()
        now = timezone.now()
        point = Point(-119.7871, 36.7378, srid=4326)

        self.purpleair = PurpleAir.objects.get(sensor_id=8892)
        create_hourly_data_for_monitor(self.purpleair, minutes=5)

        self.vozbox = VOZBox.objects.create(
            sensor_id='e00fce68pinned',
            name='VOZbox',
            position=point,
            location=VOZBox.LOCATION.outside,
        )
        self.vozbox.create_entry(entry_models.PM25, sensor='a', timestamp=now, value=Decimal('10.0'))
        self.vozbox.create_entry(entry_models.PM25, sensor='b', timestamp=now, value=Decimal('4.0'))
        self.vozbox.create_entry(
            entry_models.O3,
            sensor='1',
            timestamp=now,
            stage=entry_models.O3.Stage.CALIBRATED,
            processor=processors.VOZBox_QuinnCal.name,
            value=Decimal('35.0'),
        )

        self.cimis = CIMIS.objects.create(
            name='CIMIS Station',
            station_number='2',
            position=point,
            location=CIMIS.LOCATION.outside,
        )
        self.cimis.create_entry(entry_models.Temperature, timestamp=now, value=Decimal('75.0'))
        self.cimis.create_entry(entry_models.Humidity, timestamp=now, value=Decimal('40.0'))

        # Temperature is published for these types only with a DefaultCalibration row.
        for monitor_type in ('cimis', 'purpleair'):
            DefaultCalibration.objects.get_or_create(monitor_type=monitor_type, entry_type='temperature')
        self.purpleair.create_entry(entry_models.Temperature, timestamp=now, value=Decimal('70.0'))

        # More than one monitor per answer, so the order is part of the pin.
        for i, name in enumerate(('Aardvark', 'Zebra')):
            extra = PurpleAir.objects.create(
                name=f'{name} PurpleAir',
                sensor_id=91010 + i,
                position=point,
                location=PurpleAir.LOCATION.outside,
            )
            extra.create_entry(entry_models.PM25, sensor='a', timestamp=now, value=Decimal('10.0'),
                stage=entry_models.PM25.Stage.CLEANED)
            extra.create_entry(entry_models.Temperature, timestamp=now, value=Decimal('70.0'))
            extra_voz = VOZBox.objects.create(
                sensor_id=f'e00fce68extra{i}',
                name=f'{name} VOZbox',
                position=point,
                location=VOZBox.LOCATION.outside,
            )
            extra_voz.create_entry(
                entry_models.O3,
                sensor='1',
                timestamp=now,
                stage=entry_models.O3.Stage.CALIBRATED,
                processor=processors.VOZBox_QuinnCal.name,
                value=Decimal('30.0'),
            )

        self.hidden = PurpleAir.objects.create(
            name='Hidden PurpleAir',
            sensor_id=91001,
            position=point,
            location=PurpleAir.LOCATION.outside,
            is_hidden=True,
        )
        self.hidden.create_entry(entry_models.PM25, sensor='a', timestamp=now, value=Decimal('10.0'),
            stage=entry_models.PM25.Stage.CLEANED)

        self.stale = PurpleAir.objects.create(
            name='Stale PurpleAir',
            sensor_id=91002,
            position=point,
            location=PurpleAir.LOCATION.outside,
        )
        self.stale.create_entry(
            entry_models.PM25,
            sensor='a',
            timestamp=now - timedelta(days=settings.MONITOR_ACTIVE_WINDOW_DAYS + 1),
            value=Decimal('10.0'),
            stage=entry_models.PM25.Stage.CLEANED,
        )

    def tearDown(self):
        cache.clear()

    @contextmanager
    def case(self, threshold, entry_type):
        with override_settings(MONITOR_HEALTHY_THRESHOLD=threshold):
            with self.subTest(threshold=threshold, entry_type=entry_type):
                cache.clear()
                yield

    def test_body_matches_base(self):
        for threshold, entry_type in CASES:
            with self.case(threshold, entry_type):
                cache.clear()
                current = fetch(current_data, entry_type)
                cache.clear()
                base = fetch(BaseCurrentData.as_view(), entry_type)
                assert current.status_code == base.status_code == 200
                assert current['Content-Type'] == base['Content-Type']
                assert body(current) == body(base)

    @override_settings(MONITOR_HEALTHY_THRESHOLD=0)
    def test_pin_compares_a_non_empty_answer(self):
        for view in (current_data, BaseCurrentData.as_view()):
            cache.clear()
            content = body(fetch(view, 'pm25'))
            assert str(self.purpleair.pk).encode() in content
            assert str(self.cimis.pk).encode() not in content

    def test_cache_sequence(self):
        for threshold, entry_type in CASES:
            with self.case(threshold, entry_type):
                first = fetch(current_data, entry_type)
                assert first['X-Cache-Status'] == 'MISS'
                expected = body(first)

                second = fetch(current_data, entry_type)
                assert second['X-Cache-Status'] == 'HIT'
                assert body(second) == expected

                bypass = fetch(current_data, entry_type, {'_cc': 1})
                assert bypass['X-Cache-Status'] == 'BYPASS'
                assert body(bypass) == expected

                for response in (second, bypass):
                    assert response.status_code == first.status_code
                    assert response['Content-Type'] == first['Content-Type']

    def test_cache_key_literal(self):
        for entry_type in ENTRY_TYPES:
            kwargs = {'entry_type': entry_type}
            url = reverse('api:v2:monitors:current-data', kwargs=kwargs)
            expected = BASE_KEY + hashlib.sha1(f'entry_type={entry_type}'.encode()).hexdigest()
            for params in ({}, {'_cc': 1}):
                with self.subTest(entry_type=entry_type, params=params):
                    view = endpoints.CurrentData()
                    view.request = factory.get(url, params)
                    view.kwargs = kwargs
                    assert view.get_view_cache_key() == expected

    def test_query_count_matches_base(self):
        for threshold, entry_type in CASES:
            with self.case(threshold, entry_type):
                counts = []
                for view in (current_data, BaseCurrentData.as_view()):
                    cache.clear()
                    with CaptureQueriesContext(connection) as ctx:
                        body(fetch(view, entry_type))
                    counts.append(len(ctx))
                assert counts[0] == counts[1]
