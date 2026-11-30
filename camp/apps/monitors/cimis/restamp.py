'''
Re-pull a CIMIS station's stored history and stamp it at the start of each
hour (CIMIS.parse_timestamp), replacing rows stamped the old way
(CIMIS.legacy_timestamp: end of the hour on the Pacific wall clock).

The history is re-stamped in chunks, from the first stored date through today
(Pacific): one API request and one short transaction each. A chunk starts on
the first stored date or on a boundary (a month 1st whose 00:00 Pacific is
PDT), where the old and new stamps name the same instant, so no row straddles
two chunks. Each chunk deletes its window and writes the same rows whether it
held old rows, new rows or both, so chunks can be run in any order and any
number of times: a stopped or failed run is finished by running it again.
'''
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone as dt_timezone
import time as time_module
from time import perf_counter

import sentry_sdk

from django.conf import settings
from django.db import transaction
from django.db.models import Min
from django.db.models.functions import ExtractHour, TruncDate
from django.utils import timezone

from camp.apps.monitors.cimis.api import CIMISAPI
from camp.apps.monitors.cimis.models import CIMIS
from camp.apps.monitors.models import LatestEntry
from camp.utils.datetime import localtime


@dataclass
class RestampResult:
    monitor_id: str
    start: date | None
    # None when a stop came before the first chunk was written.
    end: date | None
    labels: int
    deleted: int
    written: int
    # Rows in the delete window, by entry type.
    deleted_by_type: dict = field(default_factory=dict)
    # Malformed records skipped, as the live ingest skips them.
    skipped: int = 0
    # The chunks finished, in order.
    chunks: list = field(default_factory=list)
    # A stop ended the run after the last of `chunks` (maybe none).
    stopped: bool = False


class StopRequested(Exception):
    '''
    Raised by restamp_station's `sleep` when a stop arrived during a wait (a
    pause, the quiet-window wait or a CIMIS retry backoff). Every wait comes
    before a fetch or after a commit, so nothing is half written.
    '''


@dataclass
class ChunkResult:
    start: date
    end: date
    labels: int
    deleted: int
    written: int
    skipped: int
    # Rows in the delete window, by entry type.
    deleted_by_type: dict
    fetch_seconds: float = 0.0
    write_seconds: float = 0.0


class TodayMoved(Exception):
    '''Pacific midnight passed since the chunk was planned; re-plan it.'''


# CIMIS answers at most 5,020 station-hours per request: 209 days of 24 hours.
MAX_CHUNK_DAYS = 209


def is_boundary(day):
    '''
    A date a chunk may start on: a month 1st whose 00:00 Pacific is PDT. Under
    PDT the old and new stamps name the same instant, so no row straddles it.
    '''
    if day.day != 1:
        return False
    midnight = datetime.combine(day, time.min, tzinfo=settings.DEFAULT_TIMEZONE)
    return midnight.utcoffset() == timedelta(hours=-7)


def chunk_end(start, today):
    '''The day before the first boundary after start, capped at today.'''
    day = start
    while True:
        day = date(day.year + (day.month == 12), day.month % 12 + 1, 1)
        if day > today:
            end = today
            break
        if is_boundary(day):
            end = day - timedelta(days=1)
            break
    assert (end - start).days + 1 <= MAX_CHUNK_DAYS
    return end


def plan_chunks(start, today):
    '''Consecutive (start, end) pairs covering start through today.'''
    chunks = []
    while start <= today:
        end = chunk_end(start, today)
        chunks.append((start, end))
        start = end + timedelta(days=1)
    return chunks


class ShortAnswer(Exception):
    '''The API returned fewer labels for a date than it has stored hours.'''


def first_stored_date(monitor):
    '''The Pacific date of the station's earliest entry in any CIMIS table.'''
    earliest = [
        EntryModel.objects.filter(monitor_id=monitor.pk).aggregate(first=Min('timestamp'))['first']
        for EntryModel in CIMIS.ENTRY_CONFIG
    ]
    earliest = [timestamp for timestamp in earliest if timestamp is not None]
    if not earliest:
        return None
    return localtime(min(earliest)).date()


def fetch_records(monitor, start, end, api):
    '''This station's records from start to end, in one API request.'''
    providers = api.get_hourly_data(
        station_numbers=[monitor.station_number],
        start_date=start,
        end_date=end,
        data_items=list(CIMIS.ENTRY_MAP.keys()),
    )
    return [
        record
        for provider in providers
        for record in provider.get('Records', [])
        if record.get('Station') == monitor.station_number
    ]


def stored_hours(monitor, start, end):
    '''
    {date: distinct stored Pacific hours} for the dates in [start, end] with
    stored rows for this station. Only rows from 01:00 Pacific up to midnight
    count: under both the old stamps (end of hour) and the new ones (start of
    hour, PST) those belong to that date's labels, while the midnight hour can
    be either day's. A date holds at most 23 of them; CIMIS answers 24 labels.
    '''
    tz = settings.DEFAULT_TIMEZONE
    hours = set()
    for EntryModel in CIMIS.ENTRY_CONFIG:
        hours.update(
            EntryModel.objects
            .filter(monitor_id=monitor.pk)
            .annotate(day=TruncDate('timestamp', tzinfo=tz), hour=ExtractHour('timestamp', tzinfo=tz))
            .filter(day__gte=start, day__lte=end, hour__gte=1)
            .values_list('day', 'hour')
            .distinct()
        )
    return Counter(day for day, _hour in hours)


def check_answer(monitor, start, end, records):
    '''
    Every stored date must come back with at least as many distinct labels as
    it has stored hours; otherwise the chunk would delete hours it can't write.
    '''
    labels = Counter(date_label for date_label, _hour in {(r.get('Date'), r.get('Hour')) for r in records})
    short = sorted(
        (day, labels[day.isoformat()], count)
        for day, count in stored_hours(monitor, start, end).items()
        if labels[day.isoformat()] < count
    )
    if short:
        shown = ', '.join(f'{day.isoformat()} ({got} of {count})' for day, got, count in short[:10])
        more = f' (and {len(short) - 10} more)' if len(short) > 10 else ''
        raise ShortAnswer(
            f'CIMIS returned fewer labels than stored hours for {len(short)} date(s): {shown}{more}. '
            'Nothing written for these dates; earlier chunks are kept.'
        )


def delete_window(monitor, start, end):
    '''The old stamps of [start 0100, end 2400], inclusive.'''
    return (
        monitor.legacy_timestamp({'Date': start.isoformat(), 'Hour': '0100'}),
        monitor.legacy_timestamp({'Date': end.isoformat(), 'Hour': '2400'}),
    )


def rebuild_latest_entries(monitor):
    entry_types = [EntryModel.entry_type for EntryModel in CIMIS.ENTRY_CONFIG]
    LatestEntry.objects.filter(monitor_id=monitor.pk, entry_type__in=entry_types).delete()
    for EntryModel in CIMIS.ENTRY_CONFIG:
        newest = (
            EntryModel.objects
            .filter(monitor_id=monitor.pk, stage=EntryModel.Stage.RAW)
            .order_by('-timestamp')
            .first()
        )
        if newest is not None:
            monitor.update_latest_entry(newest)


def today():
    return localtime().date()


def now():
    return timezone.now()


QUIET_WAIT_SECONDS = 30


def in_quiet_window(moment):
    '''
    When the live ingest writes: the :45 hourly import (local minute 40-49)
    and finalize_cimis_data (12:00-12:09 UTC).
    '''
    if 40 <= localtime(moment).minute <= 49:
        return True
    utc_moment = moment.astimezone(dt_timezone.utc)
    return utc_moment.hour == 12 and utc_moment.minute <= 9


def wait_for_quiet(sleep, on_wait=None):
    '''Sleep in 30 s steps while the live ingest may be writing.'''
    while in_quiet_window(now()):
        if on_wait is not None:
            on_wait()
        sleep(QUIET_WAIT_SECONDS)


UNIQUE_FIELDS = ['monitor', 'timestamp', 'sensor', 'stage', 'processor']


def build_rows(monitor, records):
    '''
    The entries the live ingest would save for these records, keyed by entry
    model and UTC timestamp; a repeated label keeps its last reading, as the
    live upsert would. A malformed record is skipped and counted, keeping the
    readings it yielded before the error, as handle_payload keeps the entries
    it already saved.
    '''
    rows = {EntryModel: {} for EntryModel in CIMIS.ENTRY_CONFIG}
    skipped = 0
    for record in records:
        try:
            for EntryModel, timestamp, value in monitor.readings(record):
                timestamp = timestamp.astimezone(dt_timezone.utc)
                # The raw value, as create_entry passes it: the column's own
                # save path rounds it the same way for both.
                rows[EntryModel][timestamp] = monitor.initialize_entry(EntryModel, timestamp=timestamp, value=value)
        except (KeyError, ValueError, TypeError, AttributeError):
            sentry_sdk.capture_exception()
            skipped += 1
    return rows, skipped


def window_querysets(monitor, start, end):
    window_start, window_end = delete_window(monitor, start, end)
    return {
        EntryModel: EntryModel.objects.filter(
            monitor_id=monitor.pk,
            timestamp__gte=window_start,
            timestamp__lte=window_end,
        )
        for EntryModel in CIMIS.ENTRY_CONFIG
    }


def count_window(monitor, start, end):
    '''Rows in the delete window of [start, end], by entry type.'''
    return {
        EntryModel.entry_type: qs.count()
        for EntryModel, qs in window_querysets(monitor, start, end).items()
    }


def latest_is_stale(monitor, rows, window_start, window_end, entry_types):
    '''
    Whether the chunk may have changed the station's LatestEntry rows: one
    points into the window (its entry was deleted), the chunk wrote a row
    newer than it, or it wrote rows of an entry type that has none.
    '''
    newest_stored = {}
    for entry_type, timestamp in (
        LatestEntry.objects
        .filter(monitor_id=monitor.pk, entry_type__in=entry_types)
        .values_list('entry_type', 'timestamp')
    ):
        if window_start <= timestamp <= window_end:
            return True
        newest_stored[entry_type] = max(timestamp, newest_stored.get(entry_type, timestamp))

    for EntryModel, entries in rows.items():
        if not entries:
            continue
        stored = newest_stored.get(EntryModel.entry_type)
        if stored is None or max(entries) > stored:
            return True
    return False


def write_chunk(monitor, start, end, records, today_is=None):
    '''
    Replace the station's rows in the delete window of [start, end] with the
    rows built from `records`, in one transaction. With `today_is`, a Pacific
    date that moved past it raises TodayMoved and nothing is written.
    '''
    rows, skipped = build_rows(monitor, records)
    window_start, window_end = delete_window(monitor, start, end)
    querysets = window_querysets(monitor, start, end)
    entry_types = [EntryModel.entry_type for EntryModel in CIMIS.ENTRY_CONFIG]

    deleted_by_type = {}
    written = 0
    began = perf_counter()
    with transaction.atomic():
        if today_is is not None and today() > today_is:
            raise TodayMoved(f'today moved past {today_is.isoformat()}')

        for EntryModel, qs in querysets.items():
            # CIMIS writes only RAW rows, so normally nothing points here;
            # clear it as on_delete=SET_NULL would.
            EntryModel.objects.filter(origin__in=qs).update(origin=None)
            # One DELETE statement: Django's collector (qs.delete()) loads
            # every row into memory and deletes them in batches.
            deleted_by_type[EntryModel.entry_type] = qs._raw_delete(qs.db)

        for EntryModel, entries in rows.items():
            if not entries:
                continue
            # A row the live ingest committed into the window after the
            # delete is updated rather than aborting the chunk.
            EntryModel.objects.bulk_create(
                entries.values(),
                batch_size=1000,
                update_conflicts=True,
                unique_fields=UNIQUE_FIELDS,
                update_fields=['value', 'modified'],
            )
            written += len(entries)

        if latest_is_stale(monitor, rows, window_start, window_end, entry_types):
            rebuild_latest_entries(monitor)

    return ChunkResult(
        start=start, end=end, labels=len(records),
        deleted=sum(deleted_by_type.values()), written=written, skipped=skipped,
        deleted_by_type=deleted_by_type, write_seconds=perf_counter() - began,
    )


def restamp_station(
    monitor: CIMIS,
    dry_run: bool,
    api: CIMISAPI | None = None,
    pause: float = 5.0,
    on_chunk=None,
    should_stop=lambda: False,
    sleep=time_module.sleep,
    on_wait=None,
) -> RestampResult:
    '''
    Re-stamp everything from the station's first stored date through today
    (Pacific), chunk by chunk. Always through today: a window ends at the old
    stamp of (end, 2400), which is 00:00 of the next day, and in PST that is
    also the new stamp of the next day's 0100. With a past end, a next day
    already ingested the new way would lose that hour (deleted, not
    re-fetched). Through today, the next day's 0100 is still in the future.

    Today is read again for every chunk, never fixed at the start: each chunk
    runs from where the last ended to the next boundary or the current today,
    and the station is done when a chunk ended on the current today. A chunk
    ending on today is written with today_is, so a Pacific midnight passing
    before its delete rolls it back (TodayMoved) and it is planned again.

    Per chunk: for a chunk holding yesterday or today, the real run first
    waits out the live ingest's quiet windows, then fetches; if the clock
    entered a quiet window during the fetch, the live task may have written
    since, so it waits again and fetches again. Then one check_answer, and the
    dry run counts the window and the malformed records while the real run
    writes the chunk. Then on_chunk(result);
    after a chunk that is not the last, should_stop() ends the run there
    (stopped=True); otherwise it sleeps `pause` seconds. A finished station
    is never stopped. `sleep` serves every wait (the pause, the quiet-window
    wait and, when no api is given, the CIMIS retry backoff) and may raise
    StopRequested: the run then ends with stopped=True and the chunk being
    fetched is not written. ShortAnswer and API
    errors propagate with the earlier chunks committed; running again
    finishes the station.
    '''
    start = first_stored_date(monitor)
    if start is None or start > today():
        return RestampResult(monitor_id=monitor.pk, start=start, end=today(), labels=0, deleted=0, written=0)

    api = api or CIMISAPI(retries=4, sleep=sleep)
    chunks = []
    stopped = False
    chunk_start = start
    while True:
        planned_today = today()
        end = chunk_end(chunk_start, planned_today)

        live = not dry_run and end >= planned_today - timedelta(days=1)
        try:
            while True:
                if live:
                    wait_for_quiet(sleep, on_wait)
                began = perf_counter()
                records = fetch_records(monitor, chunk_start, end, api)
                fetch_seconds = perf_counter() - began
                # The live task may have written after this answer was read.
                if not (live and in_quiet_window(now())):
                    break
        except StopRequested:
            stopped = True
            break
        check_answer(monitor, chunk_start, end, records)

        if dry_run:
            deleted_by_type = count_window(monitor, chunk_start, end)
            _rows, skipped = build_rows(monitor, records)
            result = ChunkResult(
                start=chunk_start, end=end, labels=len(records),
                deleted=sum(deleted_by_type.values()), written=0, skipped=skipped,
                deleted_by_type=deleted_by_type,
            )
        else:
            try:
                result = write_chunk(
                    monitor, chunk_start, end, records,
                    today_is=end if end == planned_today else None,
                )
            except TodayMoved:
                continue
        result.fetch_seconds = fetch_seconds
        chunks.append(result)

        last = end >= today()
        if on_chunk is not None:
            on_chunk(result)
        # A station that finished is not a stopped one, whatever should_stop says.
        if last:
            break
        if should_stop():
            stopped = True
            break
        try:
            sleep(pause)
        except StopRequested:
            stopped = True
            break
        chunk_start = end + timedelta(days=1)

    deleted_by_type = Counter()
    for chunk in chunks:
        deleted_by_type.update(chunk.deleted_by_type)
    return RestampResult(
        monitor_id=monitor.pk, start=start, end=chunks[-1].end if chunks else None,
        labels=sum(chunk.labels for chunk in chunks),
        deleted=sum(chunk.deleted for chunk in chunks),
        written=sum(chunk.written for chunk in chunks),
        skipped=sum(chunk.skipped for chunk in chunks),
        deleted_by_type=dict(deleted_by_type),
        chunks=chunks, stopped=stopped,
    )
