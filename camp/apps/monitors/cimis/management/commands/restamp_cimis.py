import signal
import time
from time import perf_counter

from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError

from camp.apps.monitors.cimis import restamp
from camp.apps.monitors.cimis.models import CIMIS
from camp.apps.monitors.cimis.restamp import StopRequested, first_stored_date, plan_chunks, restamp_station

STOP_SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
# How often a wait looks for a stop signal. A signal doesn't cut a
# time.sleep short (PEP 475), so long waits sleep in steps this long.
STOP_CHECK_SECONDS = 1.0


def pause_sleep(seconds):
    # Looked up at call time, so tests can patch time.sleep.
    time.sleep(seconds)


def stoppable_sleep(seconds, stop):
    '''
    Sleep `seconds` in steps of at most STOP_CHECK_SECONDS; raise
    StopRequested once `stop` holds a signal, before or during the wait.
    '''
    remaining = seconds
    while True:
        if stop:
            raise StopRequested
        if remaining <= 0:
            return
        step = min(STOP_CHECK_SECONDS, remaining)
        pause_sleep(step)
        remaining -= step


class Command(BaseCommand):
    help = (
        "Re-pull CIMIS stations' stored history, from each station's first stored date "
        'through today (Pacific), and stamp it at the start of each hour. The history is '
        're-stamped in chunks of at most 209 days: one request and one short transaction '
        'each, with --pause seconds between them. SIGINT, SIGTERM and SIGHUP finish the '
        'chunk in flight and stop; run the same command again to finish, since finished '
        'chunks are rewritten to the same rows. A failed station keeps its finished chunks.'
    )

    def add_arguments(self, parser):
        parser.add_argument('--monitor', action='append', dest='monitors', default=[],
                            help='CIMIS monitor id (repeatable; required)')
        parser.add_argument('--dry-run', action='store_true', help='Fetch and count; write nothing')
        parser.add_argument('--pause', type=float, default=5.0, metavar='SECONDS',
                            help='Seconds to wait after every chunk and between stations (default 5)')

    def say(self, stream, text):
        '''Write a line; a closed stdout or stderr (a hung-up connection) must not stop the work.'''
        try:
            stream.write(text)
        except (BrokenPipeError, OSError):
            pass

    def out(self, text):
        self.say(self.stdout, text)

    def err(self, text):
        self.say(self.stderr, self.style.ERROR(text))

    def handle(self, *args, **options):
        if not options['monitors']:
            raise CommandError('--monitor is required (one or more CIMIS monitor ids).')

        monitors = []
        for monitor_id in options['monitors']:
            try:
                monitors.append(CIMIS.objects.get(pk=monitor_id))
            except (CIMIS.DoesNotExist, ValidationError, ValueError):
                raise CommandError(f'No CIMIS monitor with id {monitor_id!r}.')

        stop = []
        previous = {sig: signal.getsignal(sig) for sig in STOP_SIGNALS}
        for sig in STOP_SIGNALS:
            signal.signal(sig, lambda signum, frame: stop.append(signum))
        try:
            self.run_stations(monitors, options, stop)
        finally:
            for sig, handler in previous.items():
                signal.signal(sig, handler)

    def run_stations(self, monitors, options, stop):
        dry_run = options['dry_run']
        pause = options['pause']
        if dry_run:
            self.out('Dry run: nothing will be written.')

        failed = []
        last = None
        for number, monitor in enumerate(monitors):
            if stop:
                self.stopped(last, failed, monitor)
            if number:
                try:
                    stoppable_sleep(pause, stop)
                except StopRequested:
                    # A stop during the pause ends the run before this station.
                    self.stopped(last, failed, monitor)
            self.out(f'{monitor.name} ({monitor.pk})')

            start = first_stored_date(monitor)
            if start is None:
                self.out('  nothing stored')
                continue
            self.out(f'  first stored date: {start}')
            planned = plan_chunks(start, restamp.today())
            self.out(f'  chunks planned: {len(planned)}')
            for chunk_start, chunk_end in planned:
                self.out(f'    {chunk_start}..{chunk_end}')

            finished = []

            def on_chunk(chunk):
                finished.append(chunk)
                self.out(self.chunk_line(chunk, dry_run))

            began = perf_counter()
            try:
                result = restamp_station(
                    monitor, dry_run=dry_run, pause=pause, on_chunk=on_chunk,
                    should_stop=lambda: bool(stop), sleep=lambda seconds: stoppable_sleep(seconds, stop),
                    on_wait=lambda: self.out('  waiting for the live import to pass (:40-:49 / 12:00-12:09 UTC)'),
                )
            except Exception as error:
                failed.append(str(monitor.pk))
                self.err(f'  failed after {len(finished)} finished chunk(s): {error}')
                continue

            if not result.chunks:
                if result.stopped:
                    # Stopped while waiting to fetch this station's first chunk.
                    self.stopped(None, failed, monitor)
                self.out('  nothing stored')
                continue

            self.out(f'  end: {result.end}')
            self.out(f'  labels fetched: {result.labels}')
            self.out('  rows in the window:')
            for entry_type, count in result.deleted_by_type.items():
                self.out(f'    {entry_type}: {count}')
            self.out(f'  rows in the window, total: {result.deleted}')
            self.out(f'  rows written: {result.written}')
            self.out(f'  malformed records skipped: {result.skipped}')
            self.out(f'  time: {perf_counter() - began:.0f}s')

            last = (monitor, result.chunks[-1])
            if result.stopped:
                self.stopped(last, failed)

        if failed:
            raise CommandError(f'Failed for: {", ".join(failed)}')

    def chunk_line(self, chunk, dry_run):
        written = '(dry run)' if dry_run else f'written {chunk.written}'
        return (
            f'  {chunk.start}..{chunk.end}: labels {chunk.labels}, in window {chunk.deleted}, '
            f'{written}, skipped {chunk.skipped}, fetch {chunk.fetch_seconds:.1f}s, '
            f'write {chunk.write_seconds:.1f}s'
        )

    def stopped(self, last, failed, before=None):
        '''
        End the run on a stop signal. `last` is (monitor, chunk) of the last
        chunk written; without it, `before` is the station nothing was written
        for. The stations that failed earlier are named too, since
        this is the run's last line.
        '''
        if last is None:
            message = f'Stopped before {before.pk}; run the same command again to finish.'
        else:
            monitor, chunk = last
            message = (
                f'Stopped after {monitor.pk} chunk {chunk.start}..{chunk.end}; '
                'run the same command again to finish.'
            )
        if failed:
            message += f' Failed for: {", ".join(failed)}'
        raise CommandError(message)
