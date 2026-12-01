import re
import signal
from decimal import Decimal
from datetime import date, datetime, timedelta, timezone as dt_timezone
from io import StringIO
from unittest.mock import MagicMock, patch

import pytest
import requests

from django.contrib.gis.geos import Point
from django.db.models.query import QuerySet
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase

from camp.apps.entries import models as entry_models
from camp.apps.monitors.cimis.api import CIMISError
from camp.apps.monitors.cimis.models import CIMIS
from camp.apps.monitors.cimis import restamp
from camp.apps.monitors.cimis.restamp import (
    MAX_CHUNK_DAYS, ChunkResult, RestampResult, ShortAnswer, StopRequested, TodayMoved, count_window, delete_window,
    is_boundary, plan_chunks, restamp_station, write_chunk,
)
from camp.apps.monitors.models import LatestEntry, Monitor
from camp.utils.datetime import localtime


HOURS = [f'{h:02d}00' for h in range(1, 25)]


def utc(day, hour):
    return datetime(day.year, day.month, day.day, tzinfo=dt_timezone.utc) + timedelta(hours=hour)


def make_record(day, hour, station='2', temp=None, humidity=None):
    '''A CIMIS hourly record. Values derive from the label unless given.'''
    hour_number = int(hour[:2])
    if temp is None:
        temp = 50 + hour_number + day.day / 10
    if humidity is None:
        humidity = 20 + hour_number
    return {
        'Date': day.isoformat(),
        'Hour': hour,
        'Station': station,
        'HlyAirTmp': {'Value': f'{temp:.1f}', 'Qc': ' ', 'Unit': '(F)'},
        'HlyRelHum': {'Value': str(humidity), 'Qc': ' ', 'Unit': '(%)'},
    }


def dates(start, end):
    day = start
    while day <= end:
        yield day
        day += timedelta(days=1)


def fake_api(station='2', days=None, error_on=None, temp_offset=0, extra=None, hours=None):
    '''
    An API stand-in returning 24 hours for every date in the requested range
    (or only `days`, when given), and raising CIMISError when the range holds
    `error_on`. `hours` maps a date to the labels answered for it (a partial
    day). `extra` records are answered with the range holding their date.
    '''
    def get_hourly_data(station_numbers, start_date, end_date, data_items):
        if error_on is not None and start_date <= error_on <= end_date:
            raise CIMISError('CIMIS is down')
        records = []
        for day in dates(start_date, end_date):
            if days is not None and day not in days:
                continue
            for number in station_numbers:
                for hour in (hours or {}).get(day, HOURS):
                    record = make_record(day, hour, station=number)
                    record['HlyAirTmp']['Value'] = f"{float(record['HlyAirTmp']['Value']) + temp_offset:.1f}"
                    records.append(record)
        records.extend(
            r for r in (extra or [])
            if start_date <= date.fromisoformat(r['Date']) <= end_date
        )
        return [{'Name': 'cimis', 'Records': records}]

    api = MagicMock()
    api.get_hourly_data.side_effect = get_hourly_data
    return api


def requested(api):
    return [(c.kwargs['start_date'], c.kwargs['end_date']) for c in api.get_hourly_data.call_args_list]


def make_station(station_number='2'):
    return CIMIS.objects.create(
        name=f'CIMIS #{station_number}',
        station_number=station_number,
        position=Point(-119.7871, 36.7378, srid=4326),
        location=CIMIS.LOCATION.outside,
    )


def make_dash_station(station_number='2'):
    '''
        A station whose id starts with "-", as about 1 in 64 random ids do.
        A command line given it as a separate argument (`--monitor <id>`)
        reads it as an option; only `--monitor=<id>` works.
    '''
    import uuid
    from smalluuid import SmallUUID
    raw = bytearray(uuid.uuid4().bytes)
    raw[0] = 0xF8 | (raw[0] & 0x03)
    station = make_station(station_number)
    CIMIS.objects.filter(pk=station.pk).delete()
    station.pk = station.id = SmallUUID(bytes=bytes(raw))
    station.save(force_insert=True)
    assert str(station.pk).startswith('-')
    return station


def store_legacy(monitor, days, hours=HOURS):
    '''Store rows the way the old ingest did: end-of-hour Pacific wall clock.'''
    count = 0
    for day in days:
        for hour in hours:
            record = make_record(day, hour, station=monitor.station_number)
            timestamp = monitor.legacy_timestamp(record)
            monitor.create_entry(entry_models.Temperature, timestamp=timestamp, value=record['HlyAirTmp']['Value'])
            monitor.create_entry(entry_models.Humidity, timestamp=timestamp, value=record['HlyRelHum']['Value'])
            count += 2
    return count


def rows(monitor, EntryModel=entry_models.Temperature):
    return set(
        EntryModel.objects
        .filter(monitor_id=monitor.pk)
        .values_list('timestamp', 'value')
    )


def all_rows(monitor):
    return {
        EntryModel: rows(monitor, EntryModel)
        for EntryModel in CIMIS.ENTRY_CONFIG
    }


def store_legacy_bulk(monitor, start, end):
    '''
    store_legacy for a long range: the same rows, inserted in bulk. Two labels
    with one old stamp (spring forward) keep the later one, as the old upsert did.
    '''
    entries = {entry_models.Temperature: {}, entry_models.Humidity: {}}
    for day in dates(start, end):
        for hour in HOURS:
            record = make_record(day, hour, station=monitor.station_number)
            timestamp = monitor.legacy_timestamp(record)
            for EntryModel, field in [(entry_models.Temperature, 'HlyAirTmp'), (entry_models.Humidity, 'HlyRelHum')]:
                entries[EntryModel][timestamp.astimezone(dt_timezone.utc)] = monitor.initialize_entry(
                    EntryModel, timestamp=timestamp, value=record[field]['Value'],
                )
    for EntryModel, batch in entries.items():
        EntryModel.objects.bulk_create(batch.values(), batch_size=1000)
    restamp.rebuild_latest_entries(monitor)


# 19:00 Pacific, outside both quiet windows.
NOT_QUIET = datetime(2025, 7, 1, 2, 0, tzinfo=dt_timezone.utc)


def through(end):
    '''Make `end` today (Pacific) for the restamp.'''
    return patch('camp.apps.monitors.cimis.restamp.today', return_value=end)


def restamp_through(monitor, end, now=NOT_QUIET, **kwargs):
    '''restamp_station with today fixed, the clock outside the quiet windows and no real sleeps.'''
    kwargs.setdefault('sleep', MagicMock())
    with through(end), patch('camp.apps.monitors.cimis.restamp.now', return_value=now):
        return restamp_station(monitor, **kwargs)


def offset_temp(record, temp_offset):
    '''The temperature fake_api(temp_offset=...) answers for this record.'''
    return Decimal(f"{float(record['HlyAirTmp']['Value']) + temp_offset:.1f}")


def single_pass(monitor, start, end, temp_offset=0):
    '''
    {new timestamp: value} per entry type for every record
    fake_api(temp_offset=...) answers. An offset tells rows a run wrote from
    rows it left alone: under PDT the old and new stamps are the same instant.
    '''
    records = [make_record(day, hour, station=monitor.station_number) for day in dates(start, end) for hour in HOURS]
    return {
        entry_models.Temperature: {monitor.parse_timestamp(r): offset_temp(r, temp_offset) for r in records},
        entry_models.Humidity: {monitor.parse_timestamp(r): int(r['HlyRelHum']['Value']) for r in records},
    }


def station_rows(monitor):
    return {
        EntryModel: dict(rows(monitor, EntryModel))
        for EntryModel in (entry_models.Temperature, entry_models.Humidity)
    }


def stored_in(monitor, start, end):
    '''The station's rows in the delete window of [start, end].'''
    return {
        EntryModel: set(qs.values_list('timestamp', 'value'))
        for EntryModel, qs in restamp.window_querysets(monitor, start, end).items()
        if EntryModel in (entry_models.Temperature, entry_models.Humidity)
    }


def legacy_in(monitor, start, end):
    records = [make_record(day, hour, station=monitor.station_number) for day in dates(start, end) for hour in HOURS]
    return {
        entry_models.Temperature: {(monitor.legacy_timestamp(r), Decimal(r['HlyAirTmp']['Value'])) for r in records},
        entry_models.Humidity: {(monitor.legacy_timestamp(r), int(r['HlyRelHum']['Value'])) for r in records},
    }


def new_in(monitor, start, end, temp_offset=0):
    return {
        EntryModel: set(values.items())
        for EntryModel, values in single_pass(monitor, start, end, temp_offset).items()
    }


class RestampStationTests(TestCase):
    def setUp(self):
        self.monitor = make_station('2')

    def test_dry_run_counts_and_writes_nothing(self):
        days = [date(2025, 7, 15), date(2025, 7, 16)]
        stored = store_legacy(self.monitor, days)
        before = all_rows(self.monitor)
        latest_before = set(LatestEntry.objects.filter(monitor=self.monitor).values_list('entry_type', 'entry_id', 'timestamp'))

        result = restamp_through(self.monitor, end=days[-1], dry_run=True, api=fake_api())

        assert isinstance(result, RestampResult)
        assert result.monitor_id == self.monitor.pk
        assert result.start == days[0]
        assert result.end == days[-1]
        assert result.labels == 48
        assert result.deleted == stored
        assert result.deleted_by_type['temperature'] == stored // 2
        assert result.written == 0
        assert all_rows(self.monitor) == before
        latest_after = set(LatestEntry.objects.filter(monitor=self.monitor).values_list('entry_type', 'entry_id', 'timestamp'))
        assert latest_after == latest_before

    def test_nothing_stored_does_nothing(self):
        api = fake_api()

        result = restamp_through(self.monitor, end=date(2025, 7, 16), dry_run=False, api=api)

        assert result.start is None
        assert (result.labels, result.deleted, result.written) == (0, 0, 0)
        api.get_hourly_data.assert_not_called()

    def test_restamps_a_pdt_day_and_a_pst_day(self):
        # Spans the end of daylight saving (2025-11-02).
        days = [date(2025, 11, 1), date(2025, 11, 2), date(2025, 11, 3)]
        store_legacy(self.monitor, [days[0], days[2]])
        legacy_stamps = {
            self.monitor.legacy_timestamp(make_record(day, hour))
            for day in [days[0], days[2]] for hour in HOURS
        }

        result = restamp_through(self.monitor, end=days[-1], dry_run=False, api=fake_api())

        expected = {
            (self.monitor.parse_timestamp(make_record(day, hour)),
             Decimal(make_record(day, hour)['HlyAirTmp']['Value']))
            for day in days for hour in HOURS
        }
        assert rows(self.monitor) == expected
        assert result.labels == 72
        assert result.written == 72 * 2

        stamps = {timestamp for timestamp, _value in rows(self.monitor)}
        new_stamps = {self.monitor.parse_timestamp(make_record(day, hour)) for day in days for hour in HOURS}
        assert stamps == new_stamps
        assert not (stamps & (legacy_stamps - new_stamps))

        # A PDT day: 0100 is 00:00-01:00 PST, i.e. 08:00 UTC.
        assert utc(days[0], 8) in stamps
        # A PST day: 2400 is 23:00 PST, i.e. 07:00 UTC the next day.
        assert utc(days[2], 31) in stamps
        assert rows(self.monitor, entry_models.Humidity) == {
            (self.monitor.parse_timestamp(make_record(day, hour)), int(make_record(day, hour)['HlyRelHum']['Value']))
            for day in days for hour in HOURS
        }

    def test_running_twice_is_a_no_op(self):
        days = [date(2025, 1, 14), date(2025, 1, 15), date(2025, 1, 16)]
        store_legacy(self.monitor, days)

        restamp_through(self.monitor, end=days[-1], dry_run=False, api=fake_api())
        first = all_rows(self.monitor)
        latest_first = set(LatestEntry.objects.filter(monitor=self.monitor).values_list('entry_type', 'timestamp'))

        result = restamp_through(self.monitor, end=days[-1], dry_run=False, api=fake_api())

        assert result.start == days[0]
        assert all_rows(self.monitor) == first
        assert len(first[entry_models.Temperature]) == 72
        latest_second = set(LatestEntry.objects.filter(monitor=self.monitor).values_list('entry_type', 'timestamp'))
        assert latest_second == latest_first

    def test_first_hour_of_a_pst_range_is_kept(self):
        start = date(2025, 1, 14)
        store_legacy(self.monitor, [start, start + timedelta(days=1)])

        restamp_through(self.monitor, end=start + timedelta(days=1), dry_run=False, api=fake_api())
        restamp_through(self.monitor, end=start + timedelta(days=1), dry_run=False, api=fake_api())

        first_hour = entry_models.Temperature.objects.filter(monitor_id=self.monitor.pk, timestamp=utc(start, 8))
        assert first_hour.count() == 1
        assert str(first_hour.get().value) == make_record(start, '0100')['HlyAirTmp']['Value']
        assert self.monitor.parse_timestamp(make_record(start, '0100')) == utc(start, 8)
        assert entry_models.Temperature.objects.filter(monitor_id=self.monitor.pk).count() == 48

    def test_latest_entry_points_at_an_existing_entry_with_the_new_newest_timestamp(self):
        days = [date(2025, 7, 15), date(2025, 7, 16)]
        store_legacy(self.monitor, days)
        # Old stamps run an hour later than the new ones, so the old latest
        # timestamp is newer than anything the restamp writes.
        old_latest = LatestEntry.objects.get(monitor=self.monitor, entry_type='temperature')
        assert old_latest.timestamp == self.monitor.legacy_timestamp(make_record(days[-1], '2400'))

        restamp_through(self.monitor, end=days[-1], dry_run=False, api=fake_api())

        newest = self.monitor.parse_timestamp(make_record(days[-1], '2400'))
        for entry_type, EntryModel in [('temperature', entry_models.Temperature), ('humidity', entry_models.Humidity)]:
            latest = LatestEntry.objects.get(monitor=self.monitor, entry_type=entry_type)
            assert latest.timestamp == newest
            entry = EntryModel.objects.get(pk=latest.entry_id)
            assert entry.monitor_id == self.monitor.pk
            assert entry.timestamp == newest
        assert LatestEntry.objects.filter(monitor=self.monitor).count() == 2

    def test_api_error_keeps_earlier_chunks_and_leaves_the_failing_one_untouched(self):
        july = (date(2025, 7, 30), date(2025, 7, 31))
        august = (date(2025, 8, 1), date(2025, 8, 2))
        store_legacy(self.monitor, [*july, *august])
        latest_before = set(LatestEntry.objects.filter(monitor=self.monitor).values_list('entry_type', 'entry_id', 'timestamp'))

        with pytest.raises(CIMISError):
            restamp_through(self.monitor, end=august[1], dry_run=False, api=fake_api(error_on=august[1], temp_offset=1))

        assert stored_in(self.monitor, *july) == new_in(self.monitor, *july, temp_offset=1)
        assert stored_in(self.monitor, *august) == legacy_in(self.monitor, *august)
        latest_after = set(LatestEntry.objects.filter(monitor=self.monitor).values_list('entry_type', 'entry_id', 'timestamp'))
        assert latest_after == latest_before

    def test_other_stations_and_other_monitor_types_are_untouched(self):
        days = [date(2025, 7, 15), date(2025, 7, 16)]
        other = make_station('5')
        store_legacy(self.monitor, days)
        store_legacy(other, days)

        purple = Monitor.objects.get(pk='jLI5fer7S0uyR7eMYNSPpg')
        for hour in range(48):
            entry_models.Temperature.objects.create(
                monitor=purple,
                location=purple.location,
                timestamp=utc(days[0], hour),
                value=70,
            )
        other_before = all_rows(other)
        other_latest = set(LatestEntry.objects.filter(monitor=other).values_list('entry_type', 'entry_id', 'timestamp'))
        purple_before = rows(purple)

        # The response also carries the other station's records.
        restamp_through(self.monitor, end=days[-1], dry_run=False, api=fake_api(temp_offset=1))

        assert all_rows(other) == other_before
        assert set(LatestEntry.objects.filter(monitor=other).values_list('entry_type', 'entry_id', 'timestamp')) == other_latest
        assert rows(purple) == purple_before
        assert len(rows(self.monitor)) == 48

    fixtures = ['purple-air.yaml']

    def test_runs_through_today_and_keeps_todays_new_style_rows(self):
        # PST. Earlier days were stored the old way; today's first hours were
        # already written the new way by the live ingest, and the API answers
        # for today only with the hours so far. The window ends at the old
        # stamp of (today, 2400), 00:00 tomorrow: the new stamp of tomorrow's
        # 0100, which can't be stored yet, so nothing past the window is lost.
        days = [date(2025, 1, 14), date(2025, 1, 15)]
        today = date(2025, 1, 16)
        store_legacy(self.monitor, days)
        so_far = HOURS[:6]
        # Today's 0100 has the old stamp of yesterday's 2400 (00:00 PST), so
        # the live ingest couldn't write it; the restamp does.
        for hour in so_far[1:]:
            self.monitor.handle_payload(make_record(today, hour))
        assert len(rows(self.monitor)) == 48 + 5

        api = fake_api(hours={today: so_far})
        result = restamp_through(self.monitor, end=today, dry_run=False, api=api)

        assert result.end == today
        assert requested(api) == [(days[0], today)]
        expected = {
            (self.monitor.parse_timestamp(make_record(day, hour)), Decimal(make_record(day, hour)['HlyAirTmp']['Value']))
            for day, hours in [(days[0], HOURS), (days[1], HOURS), (today, so_far)] for hour in hours
        }
        assert rows(self.monitor) == expected
        _window_start, window_end = delete_window(self.monitor, days[0], today)
        assert window_end == self.monitor.parse_timestamp(make_record(today + timedelta(days=1), '0100'))

    def test_today_is_the_pacific_date(self):
        from camp.apps.monitors.cimis import restamp
        assert restamp.today() == localtime().date()

    def test_a_malformed_record_is_skipped_and_the_rest_written(self):
        days = [date(2025, 7, 15), date(2025, 7, 16)]
        store_legacy(self.monitor, days)
        bad = make_record(days[0], '0100')
        bad['Hour'] = 'xx00'

        with patch('camp.apps.monitors.cimis.restamp.sentry_sdk.capture_exception') as capture:
            result = restamp_through(self.monitor, end=days[-1], dry_run=False, api=fake_api(extra=[bad]))

        assert result.skipped == 1
        assert capture.call_count == 1
        assert result.labels == 49
        assert result.written == 96
        assert rows(self.monitor) == {
            (self.monitor.parse_timestamp(make_record(day, hour)), Decimal(make_record(day, hour)['HlyAirTmp']['Value']))
            for day in days for hour in HOURS
        }

    def test_a_short_answer_for_a_stored_date_leaves_the_station_untouched(self):
        days = [date(2025, 7, 15), date(2025, 7, 16), date(2025, 7, 17)]
        store_legacy(self.monitor, days)
        before = all_rows(self.monitor)

        for dry_run in (True, False):
            with pytest.raises(ShortAnswer, match='2025-07-16'):
                restamp_through(self.monitor, end=days[-1], dry_run=dry_run, api=fake_api(days={days[0], days[2]}))

        assert all_rows(self.monitor) == before

    def test_a_partly_answered_stored_date_is_a_short_answer(self):
        days = [date(2025, 7, 15), date(2025, 7, 16), date(2025, 7, 17)]
        store_legacy(self.monitor, days)
        before = all_rows(self.monitor)
        # Every label up to noon for the 16th: 12 of its 23 stored hours (01:00-23:00).
        api = fake_api(hours={days[1]: HOURS[:12]})

        for dry_run in (True, False):
            with pytest.raises(ShortAnswer, match=r'2025-07-16 \(12 of 23\)'):
                restamp_through(self.monitor, end=days[-1], dry_run=dry_run, api=api)

        assert all_rows(self.monitor) == before

    def test_a_full_answer_passes_on_the_dst_days(self):
        days = [date(2025, 3, 9), date(2025, 11, 2)]
        store_legacy(self.monitor, days)

        result = restamp_through(self.monitor, end=days[-1], dry_run=True, api=fake_api(days=set(days)))

        assert result.labels == 48

    def test_no_labels_for_a_date_with_nothing_stored_is_fine(self):
        days = [date(2025, 7, 15), date(2025, 7, 17)]
        store_legacy(self.monitor, days)

        result = restamp_through(self.monitor, end=days[-1], dry_run=False, api=fake_api(days=set(days)))

        assert result.labels == 48
        assert len(rows(self.monitor)) == 48


class RestampChunkLoopTests(TestCase):
    def setUp(self):
        self.monitor = make_station('2')

    def test_one_request_per_chunk(self):
        store_legacy(self.monitor, [date(2025, 1, 1), date(2025, 8, 15)])
        api = fake_api()

        result = restamp_through(self.monitor, end=date(2025, 8, 15), dry_run=False, api=api)

        assert requested(api) == [
            (date(2025, 1, 1), date(2025, 3, 31)),
            (date(2025, 4, 1), date(2025, 4, 30)),
            (date(2025, 5, 1), date(2025, 5, 31)),
            (date(2025, 6, 1), date(2025, 6, 30)),
            (date(2025, 7, 1), date(2025, 7, 31)),
            (date(2025, 8, 1), date(2025, 8, 15)),
        ]
        for call in api.get_hourly_data.call_args_list:
            assert call.kwargs['station_numbers'] == ['2']
        assert [(chunk.start, chunk.end) for chunk in result.chunks] == requested(api)
        assert result.end == date(2025, 8, 15)

    def test_matches_a_single_pass(self):
        start, end = date(2025, 2, 20), date(2025, 7, 10)
        store_legacy_bulk(self.monitor, start, end)
        assert station_rows(self.monitor)[entry_models.Temperature] != single_pass(self.monitor, start, end, 1)[entry_models.Temperature]

        result = restamp_through(self.monitor, end=end, dry_run=False, api=fake_api(temp_offset=1))

        expected = single_pass(self.monitor, start, end, temp_offset=1)
        assert station_rows(self.monitor) == expected
        assert len(result.chunks) == 5
        assert result.labels == sum(chunk.labels for chunk in result.chunks) == len(expected[entry_models.Temperature])
        assert result.written == sum(chunk.written for chunk in result.chunks)
        assert result.deleted == sum(chunk.deleted for chunk in result.chunks)
        assert result.deleted_by_type['temperature'] == sum(chunk.deleted_by_type['temperature'] for chunk in result.chunks)
        assert result.stopped is False

        # The chunks in reverse order, from legacy rows again.
        for EntryModel in CIMIS.ENTRY_CONFIG:
            EntryModel.objects.filter(monitor_id=self.monitor.pk).delete()
        store_legacy_bulk(self.monitor, start, end)
        for chunk_start, chunk_end in reversed(plan_chunks(start, end)):
            write_chunk(self.monitor, chunk_start, chunk_end, chunk_records(chunk_start, chunk_end, temp_offset=2))
        assert station_rows(self.monitor) == single_pass(self.monitor, start, end, temp_offset=2)

        # The whole station a second time, over already re-stamped rows.
        restamp_through(self.monitor, end=end, dry_run=False, api=fake_api(temp_offset=3))
        assert station_rows(self.monitor) == single_pass(self.monitor, start, end, temp_offset=3)

    def test_stop_after_a_chunk_then_rerun_matches_one_pass(self):
        start, end = date(2025, 3, 25), date(2025, 6, 5)
        store_legacy_bulk(self.monitor, start, end)
        seen = []

        result = restamp_through(
            self.monitor, end=end, dry_run=False, api=fake_api(temp_offset=1),
            on_chunk=seen.append, should_stop=lambda: len(seen) >= 2,
        )

        assert result.stopped is True
        assert len(result.chunks) == 2 and seen == result.chunks
        assert [(chunk.start, chunk.end) for chunk in result.chunks] == [
            (date(2025, 3, 25), date(2025, 3, 31)), (date(2025, 4, 1), date(2025, 4, 30)),
        ]
        assert result.end == date(2025, 4, 30)
        assert stored_in(self.monitor, date(2025, 3, 25), date(2025, 4, 30)) == new_in(self.monitor, date(2025, 3, 25), date(2025, 4, 30), temp_offset=1)
        assert stored_in(self.monitor, date(2025, 5, 1), end) == legacy_in(self.monitor, date(2025, 5, 1), end)

        rerun = restamp_through(self.monitor, end=end, dry_run=False, api=fake_api(temp_offset=2))

        assert rerun.stopped is False
        assert station_rows(self.monitor) == single_pass(self.monitor, start, end, temp_offset=2)

    def test_should_stop_after_the_last_chunk_does_not_stop_the_station(self):
        store_legacy(self.monitor, [date(2025, 7, 15), date(2025, 8, 2)])
        seen = []

        result = restamp_through(
            self.monitor, end=date(2025, 8, 2), dry_run=False, api=fake_api(),
            on_chunk=seen.append, should_stop=lambda: len(seen) >= 2,
        )

        assert len(result.chunks) == 2
        assert result.stopped is False

    def test_api_failure_midway_then_rerun_matches_one_pass(self):
        start, end = date(2025, 3, 25), date(2025, 6, 5)
        store_legacy_bulk(self.monitor, start, end)
        seen = []

        with pytest.raises(CIMISError):
            restamp_through(
                self.monitor, end=end, dry_run=False,
                api=fake_api(error_on=date(2025, 5, 10), temp_offset=1), on_chunk=seen.append,
            )

        assert [(chunk.start, chunk.end) for chunk in seen] == [
            (date(2025, 3, 25), date(2025, 3, 31)), (date(2025, 4, 1), date(2025, 4, 30)),
        ]
        assert stored_in(self.monitor, date(2025, 3, 25), date(2025, 4, 30)) == new_in(self.monitor, date(2025, 3, 25), date(2025, 4, 30), temp_offset=1)
        assert stored_in(self.monitor, date(2025, 5, 1), end) == legacy_in(self.monitor, date(2025, 5, 1), end)

        restamp_through(self.monitor, end=end, dry_run=False, api=fake_api(temp_offset=2))

        assert station_rows(self.monitor) == single_pass(self.monitor, start, end, temp_offset=2)

    def test_short_answer_stops_before_that_chunk(self):
        start, end = date(2025, 4, 28), date(2025, 5, 3)
        store_legacy_bulk(self.monitor, start, end)
        answered = set(dates(start, end)) - {date(2025, 5, 2)}

        with pytest.raises(ShortAnswer, match='2025-05-02'):
            restamp_through(self.monitor, end=end, dry_run=False, api=fake_api(days=answered, temp_offset=1))

        assert stored_in(self.monitor, start, date(2025, 4, 30)) == new_in(self.monitor, start, date(2025, 4, 30), temp_offset=1)
        assert stored_in(self.monitor, date(2025, 5, 1), end) == legacy_in(self.monitor, date(2025, 5, 1), end)

    def test_today_moving_during_the_last_chunk_replans_it(self):
        start = date(2025, 11, 28)
        store_legacy(self.monitor, list(dates(start, date(2025, 12, 1))))
        clock = {'today': date(2025, 12, 1)}
        real_write_chunk = restamp.write_chunk

        def midnight_passes_in_the_write(*args, **kwargs):
            clock['today'] = date(2025, 12, 2)
            return real_write_chunk(*args, **kwargs)

        api = fake_api()
        with patch.object(restamp, 'today', side_effect=lambda: clock['today']), \
                patch.object(restamp, 'now', return_value=NOT_QUIET), \
                patch.object(restamp, 'write_chunk', side_effect=midnight_passes_in_the_write):
            result = restamp_station(self.monitor, dry_run=False, api=api, sleep=MagicMock())

        assert requested(api) == [(start, date(2025, 12, 1)), (start, date(2025, 12, 2))]
        assert [(chunk.start, chunk.end) for chunk in result.chunks] == [(start, date(2025, 12, 2))]
        assert result.end == date(2025, 12, 2)
        assert station_rows(self.monitor) == single_pass(self.monitor, start, date(2025, 12, 2))
        first_hour = self.monitor.parse_timestamp(make_record(date(2025, 12, 2), '0100'))
        assert first_hour in station_rows(self.monitor)[entry_models.Temperature]

    def test_other_stations_and_repeated_labels_in_an_answer(self):
        days = [date(2025, 7, 15), date(2025, 7, 16)]
        store_legacy(self.monitor, days)
        other = [make_record(day, hour, station='9', temp=10) for day in days for hour in HOURS]
        repeat = make_record(days[1], '1200', temp=99.9)

        result = restamp_through(self.monitor, end=days[-1], dry_run=False, api=fake_api(extra=[*other, repeat]))

        expected = single_pass(self.monitor, *days)
        expected[entry_models.Temperature][self.monitor.parse_timestamp(repeat)] = Decimal('99.9')
        assert station_rows(self.monitor) == expected
        assert result.labels == 49

    def run_recording_order(self, clock, api):
        '''restamp_station through 2025-08-02, recording fetches, writes and sleeps in order.'''
        sleep = MagicMock()
        order = []
        real_fetch_records = restamp.fetch_records
        real_write_chunk = restamp.write_chunk

        def fetch(*args, **kwargs):
            order.append(('fetch', args[1]))
            return real_fetch_records(*args, **kwargs)

        def write(*args, **kwargs):
            order.append(('write', args[1]))
            return real_write_chunk(*args, **kwargs)

        sleep.side_effect = lambda seconds: order.append(('sleep', seconds))
        with through(date(2025, 8, 2)), patch.object(restamp, 'now', side_effect=clock), \
                patch.object(restamp, 'fetch_records', side_effect=fetch), \
                patch.object(restamp, 'write_chunk', side_effect=write):
            restamp_station(self.monitor, dry_run=False, api=api, pause=5, sleep=sleep)
        return order

    def test_waits_outside_quiet_windows_before_fetching_the_live_chunk(self):
        store_legacy(self.monitor, [date(2025, 7, 28), date(2025, 8, 2)])
        # 19:42, then 19:50 twice, Pacific (PDT) on today: before and after the fetch.
        clock = [datetime(2025, 8, 3, 2, minute, tzinfo=dt_timezone.utc) for minute in (42, 50, 50)]

        order = self.run_recording_order(clock, fake_api())

        assert order == [
            ('fetch', date(2025, 7, 28)), ('write', date(2025, 7, 28)), ('sleep', 5),
            ('sleep', 30), ('fetch', date(2025, 8, 1)), ('write', date(2025, 8, 1)),
        ]

    def test_refetches_the_live_chunk_when_the_quiet_window_began_during_the_fetch(self):
        days = [date(2025, 8, 1), date(2025, 8, 2)]
        store_legacy(self.monitor, days)
        # 19:39 before the fetch, 19:40 after it, then 19:50 for the wait and the re-fetch.
        clock = [datetime(2025, 8, 3, 2, minute, tzinfo=dt_timezone.utc) for minute in (39, 40, 40, 50, 50)]
        answers = iter([fake_api(temp_offset=1), fake_api(temp_offset=2)])
        api = MagicMock()
        api.get_hourly_data.side_effect = lambda **kwargs: next(answers).get_hourly_data(**kwargs)

        order = self.run_recording_order(clock, api)

        assert order == [
            ('fetch', date(2025, 8, 1)), ('sleep', 30), ('fetch', date(2025, 8, 1)), ('write', date(2025, 8, 1)),
        ]
        # The answer fetched after the wait is the one written.
        assert station_rows(self.monitor) == single_pass(self.monitor, *days, temp_offset=2)

    def test_quiet_windows(self):
        pacific = lambda h, m: localtime(datetime(2025, 8, 3, 0, 0, tzinfo=dt_timezone.utc)).replace(hour=h, minute=m)
        assert not restamp.in_quiet_window(pacific(19, 39))
        assert restamp.in_quiet_window(pacific(19, 40))
        assert restamp.in_quiet_window(pacific(19, 49))
        assert not restamp.in_quiet_window(pacific(19, 50))
        assert restamp.in_quiet_window(datetime(2025, 8, 3, 12, 0, tzinfo=dt_timezone.utc))
        assert restamp.in_quiet_window(datetime(2025, 8, 3, 12, 9, tzinfo=dt_timezone.utc))
        assert not restamp.in_quiet_window(datetime(2025, 8, 3, 12, 10, tzinfo=dt_timezone.utc))
        assert not restamp.in_quiet_window(datetime(2025, 8, 3, 11, 59, tzinfo=dt_timezone.utc))

    def test_pause_between_chunks_not_after_the_last(self):
        store_legacy(self.monitor, [date(2025, 3, 30), date(2025, 6, 2)])
        sleep = MagicMock()

        result = restamp_through(self.monitor, end=date(2025, 6, 2), dry_run=False, api=fake_api(), pause=5, sleep=sleep)

        assert len(result.chunks) == 4
        assert [call.args for call in sleep.call_args_list] == [(5,)] * 3

    def test_a_stop_during_the_pause_ends_the_run_after_the_written_chunk(self):
        store_legacy(self.monitor, [date(2025, 3, 30), date(2025, 6, 2)])
        api = fake_api()

        result = restamp_through(
            self.monitor, end=date(2025, 6, 2), dry_run=False, api=api, pause=5,
            sleep=MagicMock(side_effect=StopRequested),
        )

        assert result.stopped is True
        assert [(chunk.start, chunk.end) for chunk in result.chunks] == [(date(2025, 3, 30), date(2025, 3, 31))]
        assert result.end == date(2025, 3, 31)
        assert requested(api) == [(date(2025, 3, 30), date(2025, 3, 31))]

    def test_a_stop_during_the_quiet_wait_ends_the_run_before_the_fetch(self):
        store_legacy(self.monitor, [date(2025, 7, 28), date(2025, 8, 2)])
        # 19:42 Pacific (PDT) on today: inside the :40-:49 window.
        quiet = datetime(2025, 8, 3, 2, 42, tzinfo=dt_timezone.utc)

        def sleep(seconds):
            if seconds == restamp.QUIET_WAIT_SECONDS:
                raise StopRequested

        live_before = stored_in(self.monitor, date(2025, 8, 1), date(2025, 8, 2))
        api = fake_api(temp_offset=1)
        result = restamp_through(
            self.monitor, end=date(2025, 8, 2), now=quiet, dry_run=False, api=api, pause=5,
            sleep=MagicMock(side_effect=sleep),
        )

        assert result.stopped is True
        assert requested(api) == [(date(2025, 7, 28), date(2025, 7, 31))]
        assert [(chunk.start, chunk.end) for chunk in result.chunks] == [(date(2025, 7, 28), date(2025, 7, 31))]
        # The live chunk is untouched.
        assert stored_in(self.monitor, date(2025, 8, 1), date(2025, 8, 2)) == live_before

    def test_a_stop_during_a_retry_backoff_ends_the_run_with_nothing_written(self):
        days = [date(2025, 7, 15), date(2025, 7, 16)]
        store_legacy(self.monitor, days)
        before = all_rows(self.monitor)
        sleep = MagicMock(side_effect=StopRequested)
        real_api = restamp.CIMISAPI

        with patch.object(restamp, 'CIMISAPI', side_effect=lambda **kwargs: real_api(app_key='test-key', **kwargs)), \
                patch('camp.apps.monitors.cimis.api.requests.Session.get', side_effect=requests.ConnectionError('boom')) as get:
            result = restamp_through(self.monitor, end=days[-1], dry_run=False, sleep=sleep)

        assert result.stopped is True
        assert result.chunks == []
        assert result.end is None
        assert get.call_count == 1
        # The first backoff, from the station's own retrying client.
        assert [call.args for call in sleep.call_args_list] == [(10,)]
        assert all_rows(self.monitor) == before

    def test_dry_run_fetches_checks_and_writes_nothing(self):
        start, end = date(2025, 3, 30), date(2025, 4, 2)
        store_legacy(self.monitor, list(dates(start, end)))
        before = all_rows(self.monitor)
        latest_before = latest(self.monitor)
        sleep = MagicMock()
        api = fake_api()

        with patch.object(restamp, 'write_chunk') as write:
            result = restamp_through(self.monitor, end=end, dry_run=True, api=api, pause=5, sleep=sleep)

        write.assert_not_called()
        assert requested(api) == [(start, date(2025, 3, 31)), (date(2025, 4, 1), end)]
        for chunk in result.chunks:
            assert chunk.labels == 48
            assert chunk.deleted_by_type['temperature'] == 48
            assert chunk.deleted_by_type['humidity'] == 48
            assert chunk.deleted == 96
            assert chunk.written == 0
        assert result.deleted == 192
        assert [call.args for call in sleep.call_args_list] == [(5,)]
        assert all_rows(self.monitor) == before
        assert latest(self.monitor) == latest_before

        with pytest.raises(ShortAnswer):
            restamp_through(self.monitor, end=end, dry_run=True, api=fake_api(days={start}))

    def test_dry_run_counts_the_malformed_records_the_real_run_skips(self):
        days = [date(2025, 7, 15), date(2025, 7, 16)]
        store_legacy(self.monitor, days)
        before = all_rows(self.monitor)
        bad = make_record(days[0], '0100')
        bad['Hour'] = 'xx00'

        with patch('camp.apps.monitors.cimis.restamp.sentry_sdk.capture_exception'):
            result = restamp_through(self.monitor, end=days[-1], dry_run=True, api=fake_api(extra=[bad]))

        assert result.skipped == 1
        assert result.chunks[0].skipped == 1
        assert result.written == 0
        assert all_rows(self.monitor) == before

    def test_a_failed_insert_rolls_its_chunk_back_and_keeps_the_earlier_ones(self):
        start, end = date(2025, 4, 28), date(2025, 5, 3)
        store_legacy_bulk(self.monitor, start, end)
        seen = []
        real_bulk_create = QuerySet.bulk_create

        def bulk_create(queryset, *args, **kwargs):
            # The second chunk's insert fails, after its delete.
            if seen:
                raise RuntimeError('insert failed')
            return real_bulk_create(queryset, *args, **kwargs)

        with patch.object(QuerySet, 'bulk_create', bulk_create), pytest.raises(RuntimeError, match='insert failed'):
            restamp_through(self.monitor, end=end, dry_run=False, api=fake_api(temp_offset=1), on_chunk=seen.append)

        assert [(chunk.start, chunk.end) for chunk in seen] == [(start, date(2025, 4, 30))]
        assert stored_in(self.monitor, start, date(2025, 4, 30)) == new_in(self.monitor, start, date(2025, 4, 30), temp_offset=1)
        assert stored_in(self.monitor, date(2025, 5, 1), end) == legacy_in(self.monitor, date(2025, 5, 1), end)


COMMAND = 'camp.apps.monitors.cimis.management.commands.restamp_cimis'


class RestampCommandTests(TestCase):
    def run_command(self, *args, end, api=None, now=NOT_QUIET, stdout=None, stderr=None, sleep=None):
        '''
        call_command with today fixed, the clock outside the quiet windows and
        the pauses mocked, so no test can really sleep at any hour.
        '''
        sleep = sleep if sleep is not None else MagicMock()
        with patch('camp.apps.monitors.cimis.restamp.CIMISAPI', return_value=api or fake_api()), \
                through(end), patch.object(restamp, 'now', return_value=now), \
                patch(f'{COMMAND}.time.sleep', sleep):
            call_command('restamp_cimis', *args, stdout=stdout or StringIO(), stderr=stderr or StringIO())
        return sleep

    def two_chunk_station(self):
        monitor = make_dash_station('2')
        days = [date(2025, 7, 15), date(2025, 8, 2)]
        store_legacy(monitor, days)
        return monitor, days

    def test_command_requires_monitor(self):
        with pytest.raises(CommandError):
            call_command('restamp_cimis', stdout=StringIO())

    def test_command_has_no_end_option(self):
        monitor = make_dash_station('2')
        with pytest.raises(CommandError, match='--end'):
            call_command('restamp_cimis', f'--monitor={monitor.pk}', '--end', '2025-07-16', stdout=StringIO())

    def test_command_reports_a_short_answer(self):
        monitor = make_dash_station('2')
        days = [date(2025, 7, 15), date(2025, 7, 16)]
        store_legacy(monitor, days)
        before = all_rows(monitor)
        err = StringIO()

        with pytest.raises(CommandError, match=re.escape(str(monitor.pk))):
            self.run_command(f'--monitor={monitor.pk}', end=days[-1], api=fake_api(days={days[0]}), stderr=err)

        assert 'fewer labels than stored hours' in err.getvalue()
        assert '2025-07-16 (0 of 23)' in err.getvalue()
        assert 'failed after 0 finished chunk(s)' in err.getvalue()
        assert all_rows(monitor) == before

    def test_command_reports_the_chunks_kept_by_a_failed_station(self):
        monitor, days = self.two_chunk_station()
        err = StringIO()

        with pytest.raises(CommandError, match=re.escape(str(monitor.pk))):
            self.run_command(f'--monitor={monitor.pk}', end=days[-1], api=fake_api(error_on=days[-1]), stderr=err)

        assert 'failed after 1 finished chunk(s): CIMIS is down' in err.getvalue()
        assert 'nothing written' not in err.getvalue()
        assert utc(date(2025, 7, 15), 8) in {timestamp for timestamp, _value in rows(monitor)}

    def test_command_rejects_an_unknown_monitor(self):
        with pytest.raises(CommandError):
            call_command('restamp_cimis', '--monitor', 'nope', stdout=StringIO())

    def test_command_restamps_and_prints_counts(self):
        monitor = make_dash_station('2')
        days = [date(2025, 7, 15), date(2025, 7, 16)]
        store_legacy(monitor, days)
        out = StringIO()

        self.run_command(f'--monitor={monitor.pk}', end=days[-1], stdout=out)

        output = out.getvalue()
        assert '2025-07-15' in output
        assert 'labels fetched: 48' in output
        assert 'temperature: 48' in output
        assert 'written: 96' in output
        assert 'skipped: 0' in output
        stamps = {timestamp for timestamp, _value in rows(monitor)}
        assert utc(days[0], 8) in stamps

    def test_command_prints_each_chunk_and_totals(self):
        monitor, days = self.two_chunk_station()
        out = StringIO()

        self.run_command(f'--monitor={monitor.pk}', end=days[-1], stdout=out)

        output = out.getvalue()
        assert 'first stored date: 2025-07-15' in output
        assert re.search(r'^  chunks planned: 2\n    2025-07-15\.\.2025-07-31\n    2025-08-01\.\.2025-08-02\n', output, re.M)
        assert re.search(
            r'^  2025-07-15\.\.2025-07-31: labels 408, in window 48, written 816, skipped 0, '
            r'fetch \d+\.\ds, write \d+\.\ds$', output, re.M,
        )
        assert re.search(r'^  2025-08-01\.\.2025-08-02: labels 48, in window 48, written 96, ', output, re.M)
        assert 'labels fetched: 456' in output
        assert 'rows in the window, total: 96' in output
        assert 'rows written: 912' in output
        assert 'malformed records skipped: 0' in output
        assert re.search(r'^  time: \d+s$', output, re.M)

    def test_command_dry_run_writes_nothing(self):
        monitor = make_dash_station('2')
        days = [date(2025, 7, 15), date(2025, 7, 16)]
        store_legacy(monitor, days)
        before = all_rows(monitor)
        out = StringIO()

        self.run_command(f'--monitor={monitor.pk}', '--dry-run', end=days[-1], stdout=out)

        assert all_rows(monitor) == before
        assert 'dry run' in out.getvalue().lower()
        assert re.search(r'^  2025-07-15\.\.2025-07-16: labels 48, in window 96, \(dry run\), skipped 0, ', out.getvalue(), re.M)

    def test_command_pause_option_is_used(self):
        monitor, days = self.two_chunk_station()
        other = make_dash_station('3')
        store_legacy(other, days)

        sleep = self.run_command(
            f'--monitor={monitor.pk}', f'--monitor={other.pk}', '--pause', '2.5',
            end=days[-1], api=fake_api(station='2'),
        )

        # Between the chunks of each station, and between the stations, in steps of at most a second.
        steps = [call.args[0] for call in sleep.call_args_list]
        assert steps == [1.0, 1.0, 0.5] * 3

    def test_command_pause_defaults_to_five_seconds(self):
        monitor, days = self.two_chunk_station()

        sleep = self.run_command(f'--monitor={monitor.pk}', end=days[-1])

        assert [call.args for call in sleep.call_args_list] == [(1.0,)] * 5

    def test_command_prints_that_it_is_waiting_for_the_live_import(self):
        monitor = make_dash_station('2')
        days = [date(2025, 7, 15), date(2025, 7, 16)]
        store_legacy(monitor, days)
        out = StringIO()
        quiet = datetime(2025, 7, 1, 12, 5, tzinfo=dt_timezone.utc)
        # Before the fetch, after the wait, and after the fetch.
        moments = iter([quiet, NOT_QUIET, NOT_QUIET])

        with patch('camp.apps.monitors.cimis.restamp.CIMISAPI', return_value=fake_api()), through(days[-1]), \
                patch.object(restamp, 'now', side_effect=lambda: next(moments)), \
                patch(f'{COMMAND}.time.sleep', MagicMock()):
            call_command('restamp_cimis', f'--monitor={monitor.pk}', stdout=out)

        assert '  waiting for the live import to pass (:40-:49 / 12:00-12:09 UTC)' in out.getvalue()

    def test_command_stops_cleanly_on_signal(self):
        monitor, days = self.two_chunk_station()
        out = StringIO()
        real_write_chunk = restamp.write_chunk
        calls = []

        def write_then_signal(*args, **kwargs):
            result = real_write_chunk(*args, **kwargs)
            calls.append(args[1:3])
            if len(calls) == 1:
                signal.getsignal(signal.SIGTERM)(signal.SIGTERM, None)
            return result

        before = {sig: signal.getsignal(sig) for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)}
        legacy = rows(monitor)
        august = datetime(2025, 8, 1, 8, tzinfo=dt_timezone.utc)
        with patch.object(restamp, 'write_chunk', side_effect=write_then_signal):
            with pytest.raises(CommandError, match='run the same command again') as raised:
                self.run_command(f'--monitor={monitor.pk}', end=days[-1], api=fake_api(temp_offset=1), stdout=out)

        assert f'Stopped after {monitor.pk} chunk 2025-07-15..2025-07-31;' in str(raised.value)
        assert calls == [(date(2025, 7, 15), date(2025, 7, 31))]
        # Chunk 1 holds the new values; chunk 2 is still as it was stored.
        assert {row for row in rows(monitor) if row[0] < august} != {row for row in legacy if row[0] < august}
        assert {row for row in rows(monitor) if row[0] >= august} == {row for row in legacy if row[0] >= august}
        assert {sig: signal.getsignal(sig) for sig in before} == before

    def test_command_signal_after_the_last_chunk_is_not_a_stop(self):
        monitor, days = self.two_chunk_station()
        real_write_chunk = restamp.write_chunk

        def write_then_signal(*args, **kwargs):
            result = real_write_chunk(*args, **kwargs)
            if args[2] == days[-1]:
                signal.getsignal(signal.SIGTERM)(signal.SIGTERM, None)
            return result

        with patch.object(restamp, 'write_chunk', side_effect=write_then_signal):
            self.run_command(f'--monitor={monitor.pk}', end=days[-1])

    def test_command_signal_between_stations_stops_before_the_next(self):
        monitor, days = self.two_chunk_station()
        other = make_dash_station('3')
        store_legacy(other, days)
        real_write_chunk = restamp.write_chunk

        def write_then_signal(*args, **kwargs):
            result = real_write_chunk(*args, **kwargs)
            if args[2] == days[-1]:
                signal.getsignal(signal.SIGHUP)(signal.SIGHUP, None)
            return result

        with patch.object(restamp, 'write_chunk', side_effect=write_then_signal):
            with pytest.raises(CommandError, match='Stopped after .* chunk 2025-08-01..2025-08-02; run the same'):
                self.run_command(f'--monitor={monitor.pk}', f'--monitor={other.pk}', end=days[-1])

        assert {timestamp for timestamp, _value in rows(other)} == {
            other.legacy_timestamp(make_record(day, hour, station='3'))
            for day in days for hour in HOURS
        }

    def test_command_signal_during_the_pause_between_stations_stops_before_the_next(self):
        monitor, days = self.two_chunk_station()
        other = make_dash_station('3')
        store_legacy(other, days)
        pauses = []

        def sleep(seconds):
            pauses.append(seconds)
            # Past the first station's 5 s pause: the pause between the stations.
            if sum(pauses) > 5:
                signal.getsignal(signal.SIGINT)(signal.SIGINT, None)

        with pytest.raises(CommandError, match='Stopped after .* chunk 2025-08-01..2025-08-02; run the same'):
            self.run_command(f'--monitor={monitor.pk}', f'--monitor={other.pk}', end=days[-1], sleep=MagicMock(side_effect=sleep))

        assert {timestamp for timestamp, _value in rows(other)} == {
            other.legacy_timestamp(make_record(day, hour, station='3'))
            for day in days for hour in HOURS
        }

    def test_command_signal_during_the_quiet_wait_stops_within_a_second(self):
        monitor = make_dash_station('2')
        days = [date(2025, 7, 15), date(2025, 7, 16)]
        store_legacy(monitor, days)
        before = all_rows(monitor)
        api = fake_api()
        steps = []

        def sleep(seconds):
            steps.append(seconds)
            if len(steps) == 3:
                signal.getsignal(signal.SIGINT)(signal.SIGINT, None)

        quiet = datetime(2025, 7, 1, 12, 5, tzinfo=dt_timezone.utc)
        with pytest.raises(CommandError, match=re.escape(f'Stopped before {monitor.pk}; run the same command again')):
            self.run_command(f'--monitor={monitor.pk}', end=days[-1], api=api, now=quiet, sleep=MagicMock(side_effect=sleep))

        # Three 1 s steps of the 30 s wait, then the stop; nothing fetched or written.
        assert steps == [1.0, 1.0, 1.0]
        assert requested(api) == []
        assert all_rows(monitor) == before

    def test_command_signal_before_a_stations_first_chunk_names_that_station(self):
        monitor = make_dash_station('2')
        other = make_dash_station('3')
        days = [date(2025, 7, 15), date(2025, 7, 16)]
        store_legacy(monitor, days)
        store_legacy(other, days)
        other_before = all_rows(other)
        steps = []

        def sleep(seconds):
            steps.append(seconds)
            # Five 1 s steps of the pause between the stations, then two of the other's quiet wait.
            if len(steps) == 7:
                signal.getsignal(signal.SIGINT)(signal.SIGINT, None)

        # The first station's one (live) chunk is fetched outside the windows, before and
        # after its fetch; the other station's live chunk then meets 12:05 UTC and waits.
        quiet = datetime(2025, 7, 1, 12, 5, tzinfo=dt_timezone.utc)
        moments = iter([NOT_QUIET, NOT_QUIET])

        with patch('camp.apps.monitors.cimis.restamp.CIMISAPI', return_value=fake_api(station='2')), \
                through(days[-1]), patch.object(restamp, 'now', side_effect=lambda: next(moments, quiet)), \
                patch(f'{COMMAND}.time.sleep', MagicMock(side_effect=sleep)):
            with pytest.raises(CommandError) as raised:
                call_command('restamp_cimis', f'--monitor={monitor.pk}', f'--monitor={other.pk}',
                             stdout=StringIO(), stderr=StringIO())

        assert str(raised.value) == f'Stopped before {other.pk}; run the same command again to finish.'
        assert steps == [1.0] * 7
        assert all_rows(other) == other_before

    def test_command_stop_after_a_failed_station_still_names_the_failure(self):
        monitor, days = self.two_chunk_station()
        other = make_dash_station('3')
        store_legacy(other, days)
        real_write_chunk = restamp.write_chunk

        def write_then_signal(*args, **kwargs):
            result = real_write_chunk(*args, **kwargs)
            if args[0].pk == other.pk:
                signal.getsignal(signal.SIGTERM)(signal.SIGTERM, None)
            return result

        err = StringIO()
        # The first station fails on its second chunk; the stop comes after the other's first.
        with patch.object(restamp, 'write_chunk', side_effect=write_then_signal):
            with pytest.raises(CommandError) as raised:
                self.run_command(
                    f'--monitor={monitor.pk}', f'--monitor={other.pk}', end=days[-1],
                    api=fake_api(error_on=days[-1]), stderr=err,
                )

        assert str(raised.value) == (
            f'Stopped after {other.pk} chunk 2025-07-15..2025-07-31; run the same command again to finish. '
            f'Failed for: {monitor.pk}'
        )
        assert 'failed after 1 finished chunk(s)' in err.getvalue()

    def test_command_survives_a_closed_stdout(self):
        monitor, days = self.two_chunk_station()

        class ClosedPipe:
            def __init__(self):
                self.writes = 0

            def write(self, text):
                self.writes += 1
                if self.writes > 1:
                    raise BrokenPipeError

            def flush(self):
                raise BrokenPipeError

        legacy = rows(monitor)
        august = datetime(2025, 8, 1, 8, tzinfo=dt_timezone.utc)

        self.run_command(f'--monitor={monitor.pk}', end=days[-1], api=fake_api(temp_offset=1), stdout=ClosedPipe())

        # Both chunks were written.
        assert {row for row in rows(monitor) if row[0] < august} != {row for row in legacy if row[0] < august}
        assert {row for row in rows(monitor) if row[0] >= august} != {row for row in legacy if row[0] >= august}


class ChunkPlanTests(TestCase):
    def test_boundaries_are_pdt_month_firsts(self):
        for year in range(2022, 2027):
            for month in range(4, 12):
                assert is_boundary(date(year, month, 1)), (year, month)
            for month in (12, 1, 2, 3):
                assert not is_boundary(date(year, month, 1)), (year, month)
            assert not is_boundary(date(year, 6, 15))

    def test_each_winter_is_one_chunk(self):
        chunks = plan_chunks(date(2022, 1, 1), date(2026, 11, 28))
        assert (date(2022, 11, 1), date(2023, 3, 31)) in chunks
        assert (date(2023, 11, 1), date(2024, 3, 31)) in chunks

    def test_first_chunk_starting_in_winter_runs_to_march_31(self):
        chunks = plan_chunks(date(2025, 11, 20), date(2026, 11, 28))
        assert chunks[0] == (date(2025, 11, 20), date(2026, 3, 31))
        assert chunks[-1] == (date(2026, 11, 1), date(2026, 11, 28))

    def test_chunks_cover_every_date_once(self):
        today = date(2026, 11, 28)
        for start in (date(2022, 1, 1), date(2025, 12, 18)):
            chunks = plan_chunks(start, today)
            assert chunks[0][0] == start
            assert chunks[-1][1] == today
            for (_, end), (next_start, _) in zip(chunks, chunks[1:]):
                assert next_start == end + timedelta(days=1)
            for first, last in chunks:
                assert (last - first).days + 1 <= MAX_CHUNK_DAYS
            for first, _ in chunks[1:]:
                assert is_boundary(first), first

    def test_plan_through_2022_has_the_expected_count(self):
        chunks = plan_chunks(date(2022, 1, 1), date(2026, 11, 28))
        assert len(chunks) == 41
        assert max((last - first).days + 1 for first, last in chunks) == 152


def chunk_records(start, end, station='2', temp_offset=0):
    '''Every label from start to end, as the API answers them.'''
    records = []
    day = start
    while day <= end:
        for hour in HOURS:
            record = make_record(day, hour, station=station)
            record['HlyAirTmp']['Value'] = f"{float(record['HlyAirTmp']['Value']) + temp_offset:.1f}"
            records.append(record)
        day += timedelta(days=1)
    return records


def new_rows(monitor, records, EntryModel=entry_models.Temperature, field='HlyAirTmp'):
    return {
        (monitor.parse_timestamp(record), Decimal(record[field]['Value']).quantize(Decimal('0.1')))
        for record in records
    }


def latest(monitor):
    return set(LatestEntry.objects.filter(monitor=monitor).values_list('entry_type', 'entry_id', 'timestamp'))


class WriteChunkTests(TestCase):
    def setUp(self):
        self.monitor = make_station('2')

    def full_rows(self, monitor):
        return {
            EntryModel: set(
                (timestamp, value, position.ewkt, location, sensor, stage, processor)
                for timestamp, value, position, location, sensor, stage, processor in (
                    EntryModel.objects
                    .filter(monitor_id=monitor.pk)
                    .values_list('timestamp', 'value', 'position', 'location', 'sensor', 'stage', 'processor')
                )
            )
            for EntryModel in CIMIS.ENTRY_CONFIG
        }

    def test_rows_match_handle_payload(self):
        other = make_station('5')
        days = [date(2025, 7, 15), date(2025, 7, 16)]
        records = chunk_records(days[0], days[1])
        for record in records:
            record['HlyVapPres'] = {'Value': '1.234', 'Qc': ' '}
        records[0]['HlyAirTmp']['Qc'] = 'N'
        records[1]['HlyVapPres']['Value'] = '8460'
        # Half-way values round the way the column's save path rounds them.
        records[5]['HlyVapPres']['Value'] = '1.225'
        records[6]['HlyVapPres']['Value'] = '1.235'
        records[2]['HlyAirTmp']['Value'] = ''
        del records[3]['HlyRelHum']
        # Temperature is read, then the string fails: AttributeError.
        records[4]['HlyRelHum'] = 'broken'
        # A label answered twice: the last one wins.
        repeat = make_record(days[1], '1200', temp=99.9)
        repeat['HlyVapPres'] = {'Value': '2.5', 'Qc': ' '}
        records.append(repeat)

        for record in records:
            try:
                self.monitor.handle_payload(record)
            except (KeyError, ValueError, TypeError, AttributeError):
                pass

        with patch('camp.apps.monitors.cimis.restamp.sentry_sdk.capture_exception') as capture:
            result = write_chunk(other, days[0], days[1], records)

        assert result.skipped == 1
        assert capture.call_count == 1
        expected = self.full_rows(self.monitor)
        assert expected[entry_models.Temperature]
        assert self.full_rows(other) == expected
        broken_stamp = self.monitor.parse_timestamp(records[4])
        assert entry_models.Temperature.objects.filter(monitor_id=other.pk, timestamp=broken_stamp).exists()
        assert not entry_models.Humidity.objects.filter(monitor_id=other.pk, timestamp=broken_stamp).exists()

    def test_write_chunk_replaces_legacy_rows(self):
        days = [date(2025, 7, 15), date(2025, 7, 16)]
        stored = store_legacy(self.monitor, days)
        records = chunk_records(days[0], days[1], temp_offset=1)
        counted = count_window(self.monitor, days[0], days[1])

        result = write_chunk(self.monitor, days[0], days[1], records)

        assert isinstance(result, ChunkResult)
        assert (result.start, result.end) == (days[0], days[1])
        assert result.labels == 48
        assert result.deleted == stored
        assert result.deleted_by_type == counted
        assert counted['temperature'] == 48 and counted['humidity'] == 48
        assert result.written == 96
        assert result.skipped == 0
        assert rows(self.monitor) == new_rows(self.monitor, records)

    def test_rewriting_a_chunk_is_a_no_op(self):
        days = [date(2025, 7, 15), date(2025, 7, 16)]
        store_legacy(self.monitor, days)
        records = chunk_records(days[0], days[1], temp_offset=1)

        first_result = write_chunk(self.monitor, days[0], days[1], records)
        first = all_rows(self.monitor)
        second_result = write_chunk(self.monitor, days[0], days[1], records)

        assert all_rows(self.monitor) == first
        assert second_result.deleted == first_result.written == 96
        assert second_result.written == 96
        assert entry_models.Temperature.objects.filter(monitor_id=self.monitor.pk).count() == 48

    def test_fall_back_boundary_and_spring_forward_collision(self):
        fall = (date(2026, 11, 1), date(2026, 11, 3))
        spring = (date(2025, 3, 8), date(2025, 3, 10))
        for start, end in (fall, spring):
            days = [start + timedelta(days=n) for n in range(3)]
            store_legacy(self.monitor, days)
            records = chunk_records(start, end)

            write_chunk(self.monitor, start, end, records)

            for EntryModel in (entry_models.Temperature, entry_models.Humidity):
                first = self.monitor.parse_timestamp(make_record(start, '0100'))
                last = self.monitor.parse_timestamp(make_record(end, '2400'))
                stamps = {
                    timestamp for timestamp, _value in rows(self.monitor, EntryModel)
                    if first <= timestamp <= last
                }
                expected = {self.monitor.parse_timestamp(record) for record in records}
                assert stamps == expected
                assert len(stamps) == 72
            assert rows(self.monitor) >= new_rows(self.monitor, records)

        stamps = {timestamp for timestamp, _value in rows(self.monitor)}
        assert self.monitor.parse_timestamp(make_record(date(2025, 3, 9), '0200')) in stamps
        assert self.monitor.parse_timestamp(make_record(date(2025, 3, 9), '0300')) in stamps
        assert len(stamps) == 144

    def test_live_row_inside_the_window_is_updated_not_an_error(self):
        '''
        A row that is present in the window when the insert runs (here made
        right after the delete, inside the chunk's transaction) is updated by
        the upsert rather than failing the chunk on the unique key.
        '''
        days = [date(2025, 7, 15), date(2025, 7, 16)]
        store_legacy(self.monitor, days)
        records = chunk_records(days[0], days[1], temp_offset=1)
        live_record = records[-1]
        live_stamp = self.monitor.parse_timestamp(live_record)
        raw_delete = QuerySet._raw_delete
        inserted = []

        def delete_then_insert(queryset, using):
            count = raw_delete(queryset, using)
            if queryset.model is entry_models.Temperature and not inserted:
                inserted.append(entry_models.Temperature.objects.create(
                    monitor=self.monitor, location=self.monitor.location, position=self.monitor.position,
                    timestamp=live_stamp, value=12.3,
                ))
            return count

        with patch.object(QuerySet, '_raw_delete', delete_then_insert):
            write_chunk(self.monitor, days[0], days[1], records)

        assert inserted
        live = entry_models.Temperature.objects.get(monitor_id=self.monitor.pk, timestamp=live_stamp)
        assert live.value == Decimal(live_record['HlyAirTmp']['Value'])
        assert rows(self.monitor) == new_rows(self.monitor, records)

    def test_latest_entry_rebuilt_only_when_the_window_holds_it(self):
        july = (date(2025, 7, 30), date(2025, 7, 31))
        august = (date(2025, 8, 1), date(2025, 8, 2))
        store_legacy(self.monitor, [*july, *august])

        write_chunk(self.monitor, *august, chunk_records(*august, temp_offset=1))

        newest = self.monitor.parse_timestamp(make_record(august[1], '2400'))
        for EntryModel in (entry_models.Temperature, entry_models.Humidity):
            row = LatestEntry.objects.get(monitor=self.monitor, entry_type=EntryModel.entry_type)
            assert row.timestamp == newest
            entry = EntryModel.objects.get(pk=row.entry_id)
            assert (entry.monitor_id, entry.timestamp) == (self.monitor.pk, newest)
        before = latest(self.monitor)

        with patch.object(restamp, 'rebuild_latest_entries') as rebuild:
            write_chunk(self.monitor, *july, chunk_records(*july, temp_offset=1))

        rebuild.assert_not_called()
        assert latest(self.monitor) == before

    def test_latest_entry_rebuilt_when_the_chunk_writes_newer_rows(self):
        july = (date(2025, 7, 30), date(2025, 7, 31))
        august = (date(2025, 8, 1), date(2025, 8, 2))
        store_legacy(self.monitor, [*july])

        write_chunk(self.monitor, *august, chunk_records(*august))

        newest = self.monitor.parse_timestamp(make_record(august[1], '2400'))
        for EntryModel in (entry_models.Temperature, entry_models.Humidity):
            row = LatestEntry.objects.get(monitor=self.monitor, entry_type=EntryModel.entry_type)
            assert row.timestamp == newest
            assert EntryModel.objects.get(pk=row.entry_id).timestamp == newest

    def test_latest_entry_created_when_missing(self):
        days = (date(2025, 8, 1), date(2025, 8, 2))
        store_legacy(self.monitor, list(days))
        LatestEntry.objects.filter(monitor=self.monitor, entry_type='humidity').delete()
        records = chunk_records(*days)
        for record in records:
            record['HlyVapPres'] = {'Value': '1.234', 'Qc': ' '}

        write_chunk(self.monitor, *days, records)

        newest = self.monitor.parse_timestamp(make_record(days[1], '2400'))
        for entry_type in ('temperature', 'humidity', 'vaporpressure'):
            row = LatestEntry.objects.get(monitor=self.monitor, entry_type=entry_type)
            assert row.timestamp == newest

    def test_today_moved_rolls_back(self):
        days = [date(2026, 11, 27), date(2026, 11, 28)]
        store_legacy(self.monitor, days)
        before = all_rows(self.monitor)
        latest_before = latest(self.monitor)

        with through(date(2026, 11, 29)), pytest.raises(TodayMoved):
            write_chunk(self.monitor, days[0], days[1], chunk_records(*days, temp_offset=1), today_is=date(2026, 11, 28))

        assert all_rows(self.monitor) == before
        assert latest(self.monitor) == latest_before

    def test_today_unchanged_writes(self):
        days = [date(2026, 11, 27), date(2026, 11, 28)]
        records = chunk_records(*days)

        with through(date(2026, 11, 28)):
            write_chunk(self.monitor, days[0], days[1], records, today_is=date(2026, 11, 28))

        assert rows(self.monitor) == new_rows(self.monitor, records)

    def test_a_derived_entry_pointing_into_the_window_keeps_existing(self):
        days = [date(2025, 7, 15), date(2025, 7, 16)]
        store_legacy(self.monitor, days)
        other = make_station('5')
        source = entry_models.Temperature.objects.filter(monitor_id=self.monitor.pk).first()
        derived = entry_models.Temperature.objects.create(
            monitor=other, location=other.location, timestamp=source.timestamp, value=70,
            stage=entry_models.Temperature.Stage.CLEANED, origin=source,
        )

        write_chunk(self.monitor, days[0], days[1], chunk_records(*days))

        derived.refresh_from_db()
        assert derived.origin_id is None
        assert not entry_models.Temperature.objects.filter(pk=source.pk).exists()
