import signal

from decimal import Decimal

from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError, transaction
from django.db.models import Max, Min, Q

from camp.apps.emissions import stats
from camp.apps.emissions.audit import _failed_geoids
from camp.apps.emissions.importers import pollution_map
from camp.apps.emissions.models import EmissionsRecord, Facility, SourceImport

MAX_CONSECUTIVE_FAILURES = 10
# Facilities that can't be fetched or read (a 4xx, an unparseable body) are skipped and listed; this many in a
# row means the release, not the facilities, is bad.
MAX_CONSECUTIVE_HARD_FAILURES = 25
# A full run with more than this many of them is not complete.
MAX_FAILED = 10
# A header-only response means "not at CARB"; a long run of them is more likely CARB misbehaving.
MAX_CONSECUTIVE_EMPTY = 25
# Failures of any kind in a row with no successful (non-empty) response between them. The per-kind limits
# above reset each other, so failures that alternate between kinds would never trip them.
MAX_CONSECUTIVE_NO_SUCCESS = 25
# Unparseable facilities tolerated before any facility has worked, before the report itself is called bad.
MAX_PROBE_FAILURES = 5
# The signals that stop a run: a dyno restart (SIGTERM) or a dropped `heroku run` connection (SIGHUP).
STOP_SIGNALS = (signal.SIGTERM, signal.SIGHUP)
# CARB rounds PMT and PM2_5T to 0.001 t, so tiny differences aren't mismatches.
PM_ROUNDING = Decimal('0.0005')
# What one facility's bad values can raise; counted as a failed facility, never fatal.
APPLY_ERRORS = (ValueError, TypeError, KeyError, ArithmeticError, ValidationError, DatabaseError)
SCORE_COLUMNS = {
    'carb_cancer_score': 'CANC_SCORE',
    'carb_chronic_score': 'CHRON_SCORE',
    'carb_acute_score': 'ACUTE_SCORE',
}


def to_decimal(value):
    return None if value is None else Decimal(str(value))


def to_float(value):
    return None if value is None else float(value)


class Command(BaseCommand):
    help = "Import facility PM2.5 (and CARB's risk scores, for the audit) from CARB's Pollution Mapping Tool."

    def add_arguments(self, parser):
        parser.add_argument('--pause', type=float, default=1.0, help='Seconds between request starts (default 1.0)')
        parser.add_argument('--refresh', action='store_true', help='Refetch facilities already fetched for this report')
        parser.add_argument('--limit', type=int, help='Fetch at most this many facilities (a partial run never publishes PM2.5)')
        parser.add_argument('--facility', action='append', default=[], help='Facility sqid (repeatable); fetched whether or not already done')
        parser.add_argument('--report', help='The release to fetch (aNN_cei_facems_geoid), instead of the one the map page names')

    def find_report(self, options):
        """The release to fetch: --report, else the highest one the map page names; never older than one already stored."""
        report = options['report']
        if report:
            if not pollution_map.REPORT_NAME_RE.fullmatch(report):
                raise CommandError(f'--report must look like a24_cei_facems_geoid, not {report!r}')
        else:
            try:
                report = pollution_map.find_report()
            except pollution_map.FetchError as error:
                raise CommandError(f'Could not read the map page ({error}); name the release with --report.')
            if report is None:
                raise CommandError('The map page names no active report; name the release with --report.')
        newest = pollution_map.newest_stored_report()
        if newest is not None and report < newest:
            raise CommandError(f'{report} is older than {newest}, which is already stored; fetching it would overwrite newer values.')
        return report

    @staticmethod
    def previously_failed(report):
        """The geoids the latest import for this release listed as failed (a stamp from an earlier build may hold no list)."""
        stamp = SourceImport.objects.filter(source=pollution_map.SOURCE, version=report).order_by('-pk').first()
        return set(_failed_geoids(stamp.notes if stamp else None))

    def facilities(self, report, options, previously_failed=()):
        queryset = Facility.objects.select_related('air_district').order_by('pk')
        if options['limit'] is not None and options['limit'] < 0:
            raise CommandError('--limit must be 0 or more')
        sqids = list(dict.fromkeys(options['facility']))
        if sqids:
            queryset = queryset.filter(sqid__in=sqids)
            found = {facility.sqid for facility in queryset}
            unknown = [sqid for sqid in sqids if sqid not in found]
            if unknown:
                raise CommandError(f'Unknown facility: {", ".join(unknown)}')
        elif not options['refresh']:
            queryset = queryset.exclude(pollution_map_report=report)
            if previously_failed:
                # A rerun reaches the facilities that failed for good last time after the unfetched ones, so a
                # long run of known failures can't starve them (everything else keeps its pk order).
                ordered = sorted(queryset, key=lambda facility: pollution_map.geoid(facility) in previously_failed)
                return ordered if options['limit'] is None else ordered[:options['limit']]
        if options['limit'] is not None:
            queryset = queryset[:options['limit']]
        return queryset

    def wait(self, pause, last_start):
        """Sleep until `pause` seconds after the previous request began; return this request's start."""
        if last_start is not None:
            remaining = pause - (pollution_map.time.monotonic() - last_start)
            if remaining > 0:
                pollution_map.time.sleep(remaining)
        return pollution_map.time.monotonic()

    def apply(self, facility, rows, report, first_year, mark=True):
        """
        Write one facility's values and, unless `mark` is False, mark it fetched.
        Returns (records set, unmatched years, PM mismatches, kept). An empty
        response (header only) never nulls values the facility already has:
        `kept` is True then.
        """
        mine = {}
        for row in rows:
            if row['YEAR'] is None:
                continue
            if (str(row['CO']), row['DIS'], str(row['FACID'])) == (str(facility.county_code), facility.air_district.external_id, str(facility.facid)):
                mine[int(row['YEAR'])] = row
        records = list(facility.emissions.all())
        record_years = {record.year for record in records}
        has_values = any(
            getattr(record, field) is not None for record in records for field in ('pm25', *SCORE_COLUMNS)
        )
        kept = not rows and has_values
        set_count = mismatches = 0
        for record in ([] if kept else records):
            row = mine.get(record.year)
            record.pm25 = to_decimal(row['PM2_5T']) if row else None
            for field, column in SCORE_COLUMNS.items():
                setattr(record, field, to_float(row[column]) if row else None)
            if row:
                set_count += 1
                total = row.get('PMT')
                if record.pm is not None and total is not None:
                    total = Decimal(str(total))
                    if abs(record.pm - total) > max(Decimal('0.01') * max(abs(record.pm), abs(total)), PM_ROUNDING):
                        mismatches += 1
        unmatched = sum(1 for year in mine if year not in record_years and first_year is not None and year >= first_year)
        with transaction.atomic():
            if not kept:
                EmissionsRecord.objects.bulk_update(records, ['pm25', *SCORE_COLUMNS])
            if mark:
                facility.pollution_map_report = report
                facility.save(update_fields=['pollution_map_report'])
        return set_count, unmatched, mismatches, kept

    def handle(self, *args, **options):
        # A dyno restart sends SIGTERM and a dropped `heroku run` connection SIGHUP; turn them into
        # SystemExit so the cleanup in crawl() runs. (SIGINT is already a KeyboardInterrupt.)
        previous = {number: signal.signal(number, self.terminate) for number in STOP_SIGNALS}
        try:
            return self.crawl(options)
        finally:
            for number, handler in previous.items():
                signal.signal(number, handler)

    @staticmethod
    def terminate(signum, frame):
        raise SystemExit(128 + signum)

    def crawl(self, options):
        pause = options['pause']
        report = self.find_report(options)
        previously_failed = self.previously_failed(report)
        queryset = self.facilities(report, options, previously_failed)
        first_year = EmissionsRecord.objects.aggregate(first=Min('year'))['first']
        # Only a run over every facility can publish PM2.5 as the default: not --limit, not --facility.
        full_run = options['limit'] is None and not options['facility']

        counts = {
            'fetched': 0, 'not_found': 0, 'failures': 0, 'no_basin': 0, 'records_set': 0,
            'unmatched_years': 0, 'pm_mismatch': 0, 'kept': 0,
        }
        streak = hard_streak = empty_streak = no_success = probe_failures = 0
        # Facilities this run could not fetch or read for good (4xx, unparseable body); retried by later runs.
        failed = []
        # Facilities CARB answered with a header only, marked fetched once a real response ends the streak:
        # if the streak stops the run instead, they stay unmarked and a rerun fetches them again.
        pending = []
        first_failed = None
        # The last facility that answered with rows: it proves CARB still serves this release (the canary).
        last_good = None
        last_start = None
        try:
            for facility in queryset:
                geoid = pollution_map.geoid(facility)
                if geoid is None:
                    counts['no_basin'] += 1
                    continue
                last_start = self.wait(pause, last_start)
                try:
                    rows = pollution_map.fetch_facility(geoid, report)
                    set_count, unmatched, mismatches, kept = self.apply(facility, rows, report, first_year, mark=bool(rows))
                except pollution_map.ReportError as error:
                    counts['failures'] += 1
                    streak = 0
                    # Facilities that already failed last run are expected to fail again: they are
                    # listed, but they say nothing about whether the report is bad.
                    if geoid not in previously_failed:
                        no_success += 1
                        hard_streak += 1
                    failed.append(facility)
                    self.stderr.write(f'{geoid}: {error}')
                    if not counts['fetched'] and not Facility.objects.filter(pollution_map_report=report).exists():
                        probe_failures += 1
                        first_failed = first_failed or geoid
                        if probe_failures >= MAX_PROBE_FAILURES:
                            raise self.bad_report(report, first_failed, probe_failures)
                except pollution_map.FetchError as error:
                    counts['failures'] += 1
                    if geoid not in previously_failed:
                        no_success += 1
                    self.stderr.write(str(error))
                    if error.permanent:
                        streak = 0
                        if geoid not in previously_failed:
                            hard_streak += 1
                        failed.append(facility)
                    else:
                        streak += 1
                        hard_streak = 0
                except APPLY_ERRORS as error:
                    counts['failures'] += 1
                    if geoid not in previously_failed:
                        no_success += 1
                    streak += 1
                    hard_streak = 0
                    self.stderr.write(f'{geoid}: {error!r}')
                else:
                    streak = hard_streak = 0
                    counts['fetched'] += 1
                    if not rows:
                        counts['not_found'] += 1
                        empty_streak += 1
                        pending.append(facility.pk)
                    else:
                        empty_streak = no_success = 0
                        last_good = geoid
                        self.mark_pending(pending, report)
                    counts['kept'] += kept
                    counts['records_set'] += set_count
                    counts['unmatched_years'] += unmatched
                    counts['pm_mismatch'] += mismatches
                if streak >= MAX_CONSECUTIVE_FAILURES:
                    raise CommandError(f'{streak} failures in a row; re-run to resume')
                if hard_streak >= MAX_CONSECUTIVE_HARD_FAILURES:
                    raise CommandError(
                        f'{hard_streak} facilities in a row could not be read (last: {geoid}); '
                        f'CARB may have changed the report. Re-run to resume'
                    )
                if no_success >= MAX_CONSECUTIVE_NO_SUCCESS:
                    raise CommandError(f'{no_success} failures in a row with no success between them; re-run to resume')
                if empty_streak >= MAX_CONSECUTIVE_EMPTY:
                    # Either CARB is failing quietly or these facilities are genuinely absent from the release.
                    # A facility that returned rows for this report tells which: if CARB still answers for it,
                    # the streak is real absences. Asked once per streak (the next trip needs 25 more).
                    last_start = self.wait(pause, last_start)
                    if not self.canary_is_healthy(report, last_good):
                        raise CommandError(f'{empty_streak} empty responses in a row; CARB may be failing quietly. Re-run to resume')
                    self.mark_pending(pending, report)
                    empty_streak = 0
            self.mark_pending(pending, report)
            if probe_failures and not counts['fetched'] and not Facility.objects.filter(pollution_map_report=report).exists():
                raise self.bad_report(report, first_failed, probe_failures)
        except BaseException:
            # Committed facility values must not hide behind cached aggregates, even when the run stops early.
            if counts['fetched']:
                stats.clear_caches()
            raise

        remaining = pollution_map.fetchable(Facility.objects.exclude(pollution_map_report=report)).count()
        # Every facility fetched for this report by a run over all of them: what makes PM2.5 the default.
        # A few facilities that fail for good (listed in `failed`, retried by later runs) don't stop that.
        failed_geoids = [pollution_map.geoid(facility) for facility in failed]
        left = pollution_map.fetchable(Facility.objects.exclude(pollution_map_report=report)).exclude(
            pk__in=[facility.pk for facility in failed]).count()
        complete = full_run and left == 0 and len(failed) <= MAX_FAILED
        agreement = {}
        scored = Q(carb_cancer_score__isnull=False) | Q(carb_chronic_score__isnull=False) | Q(carb_acute_score__isnull=False)
        year = EmissionsRecord.objects.filter(scored).aggregate(year=Max('year'))['year']
        figures = {}
        if year is not None:
            figures = pollution_map.year_agreement(year)
            agreement = {'year': year, **{name: list(value) for name, value in figures.items()}}

        # The newest year with PM2.5 now: a default for later years waits for the next full crawl.
        last_year = EmissionsRecord.objects.filter(pm25__isnull=False).aggregate(year=Max('year'))['year'] if complete else None
        SourceImport.objects.create(
            source=pollution_map.SOURCE, version=report,
            notes={**counts, 'report': report, 'remaining': remaining, 'failed': failed_geoids, 'complete': complete, 'last_year': last_year, 'agreement': agreement,
                   **({'canary': last_good} if last_good else {})},
        )
        if counts['fetched'] or complete:
            stats.clear_caches()

        self.stdout.write(
            f'{report}: {counts["fetched"]:,} facilities fetched ({counts["not_found"]:,} not at CARB, '
            f'{counts["kept"]:,} kept as they were, '
            f'{counts["failures"]:,} failed, {counts["no_basin"]:,} without an air basin), '
            f'{counts["records_set"]:,} records set, {counts["unmatched_years"]:,} years without a record, '
            f'{counts["pm_mismatch"]:,} PM mismatches; {remaining:,} left'
        )
        if failed_geoids:
            self.stdout.write(f'Could not fetch or read ({len(failed_geoids)}; later runs retry them): {", ".join(failed_geoids)}')
        if complete:
            self.stdout.write('Every facility is fetched for this report: PM2.5 is now the default for years that have it.')
        if figures:
            parts = []
            for name, (rho, n) in figures.items():
                parts.append(f'{name} {"n/a" if rho is None else f"{rho:.2f}"} over {n:,}')
            self.stdout.write(f'{year} rank agreement with CARB: {", ".join(parts)}')

    @staticmethod
    def canary_geoid(report, last_good):
        """
        A facility known to have returned rows for this release: the latest one this run fetched, else the
        one an earlier run for the same release stamped as `canary`. Never a facility that merely holds
        the release (CARB may have answered empty for it and its values are an older release's).
        """
        if last_good:
            return last_good
        stamps = SourceImport.objects.filter(source=pollution_map.SOURCE, version=report).order_by('-pk')
        for notes in stamps.values_list('notes', flat=True):
            if isinstance(notes, dict) and notes.get('canary'):
                return notes['canary']
        return None

    def canary_is_healthy(self, report, last_good):
        """Does CARB still answer with rows for the canary? False when there is none, or it fails or comes back empty."""
        canary = self.canary_geoid(report, last_good)
        if canary is None:
            return False
        try:
            return bool(pollution_map.fetch_facility(canary, report))
        except (pollution_map.FetchError, pollution_map.ReportError):
            return False

    @staticmethod
    def mark_pending(pending, report):
        """The streak of empty responses is over: those facilities are fetched."""
        if pending:
            Facility.objects.filter(pk__in=pending).update(pollution_map_report=report)
            pending.clear()

    @staticmethod
    def bad_report(report, geoid, failures):
        return CommandError(
            f'{report} did not return a usable report for {failures} facilities in a row, the first {geoid}; '
            f'nothing was written. If only some facilities are bad, skip them by naming others with --facility.'
        )
