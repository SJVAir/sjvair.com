import signal

from decimal import Decimal

from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError, transaction
from django.db.models import Case, FloatField, IntegerField, Max, Min, Q, Value, When
from django.db.models.functions import Random

from camp.apps.emissions import stats
from camp.apps.emissions.importers import pollution_map
from camp.apps.emissions.models import EmissionsRecord, Facility, SourceImport

# Facilities in a row that gave no data (an empty answer or a failure) before the run stops. Failures of
# facilities already marked failed for this report when the run began don't count (nor reset the count).
MAX_CONSECUTIVE_NO_DATA = 25
# A full run that leaves more facilities than this marked failed is not complete.
MAX_FAILED = 10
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


def pm_matches(ours, theirs):
    """Whether two PM totals agree within 1% (floor: CARB's rounding)."""
    return abs(ours - theirs) <= max(Decimal('0.01') * max(abs(ours), abs(theirs)), PM_ROUNDING)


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
        parser.add_argument('--bulk', action='store_true', help="Only fill facilities CARB answered empty from the map's bulk files; no crawl")
        parser.add_argument('--report', help='The release to fetch (aNN_cei_facems_geoid), instead of the one the map page names')

    def find_report(self, options):
        """The release to fetch: --report, else the highest one the map page names; never older than one already holding values."""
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
        newest = pollution_map.newest_report_with_values()
        if newest is not None and report < newest:
            raise CommandError(f'{report} is older than {newest}, which is already stored; fetching it would overwrite newer values.')
        return report

    def facilities(self, report, options):
        """
        The facilities to fetch. A bare run skips those marked done for `report` (`report`, `empty:report`)
        and reaches the ones marked `failed:report` last, so a long run of them can't starve the rest.
        """
        queryset = Facility.objects.select_related('air_district')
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
            queryset = queryset.exclude(pollution_map_report__in=pollution_map.done_marks(report))
        queryset = queryset.annotate(prior_failed=Case(
            When(pollution_map_report=pollution_map.failed_mark(report), then=Value(1)),
            default=Value(0), output_field=IntegerField(),
        )).annotate(retry_order=Case(
            # The retry queue is shuffled, so a block of permanent failures can't starve the same facilities every run.
            When(pollution_map_report=pollution_map.failed_mark(report), then=Random()),
            default=Value(0.0), output_field=FloatField(),
        )).order_by('prior_failed', 'retry_order', 'pk')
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

    def apply(self, facility, rows, report, first_year):
        """
        Write one facility's values and mark it `report` (or `empty:report` for a header-only answer).
        Returns (records set, unmatched years, PM mismatches, kept). An empty
        response never nulls values the facility already has: `kept` is True then.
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
                    if not pm_matches(record.pm, Decimal(str(total))):
                        mismatches += 1
        unmatched = sum(1 for year in mine if year not in record_years and first_year is not None and year >= first_year)
        if rows:
            new_mark = report
        elif kept and facility.pollution_map_report == pollution_map.bulk_mark(report):
            # An empty answer doesn't undo a bulk fill: the values are still CARB's, from the bulk files.
            new_mark = pollution_map.bulk_mark(report)
        else:
            new_mark = pollution_map.empty_mark(report)
        with transaction.atomic():
            if not kept:
                EmissionsRecord.objects.bulk_update(records, ['pm25', *SCORE_COLUMNS])
            self.mark(facility, new_mark)
        return set_count, unmatched, mismatches, kept

    def fill_from_bulk(self, report):
        """
        Fill the facilities marked `empty:report` or `bulk:report` from the map's two bulk files, using a year's
        row only where its PM total matches our CEIDARS PM. Returns {'filled': facilities marked bulk,
        'years': years written, 'considered': facilities checked, 'no_match': years with candidates but none matching}. Download or parse
        failures (FetchError, ReportError) propagate.
        """
        index = pollution_map.fetch_bulk(report)
        result = self.bulk_progress = {'considered': 0, 'filled': 0, 'years': 0, 'no_match': 0}
        marks = [pollution_map.empty_mark(report), pollution_map.bulk_mark(report)]
        queryset = pollution_map.fetchable(Facility.objects).filter(pollution_map_report__in=marks)
        try:
            for facility in queryset.select_related('air_district').order_by('pk'):
                geoid = pollution_map.geoid(facility)
                result['considered'] += 1
                matched = []
                for record in facility.emissions.all():
                    candidates = index.get((geoid, record.year), [])
                    if record.pm is None or not candidates:
                        continue
                    row = next((c for c in candidates if c['PMT'] is not None and pm_matches(record.pm, c['PMT'])), None)
                    if row is None:
                        result['no_match'] += 1
                        continue
                    record.pm25 = row['PM2_5T']
                    for field, column in SCORE_COLUMNS.items():
                        setattr(record, field, to_float(row[column]))
                    matched.append(record)
                with transaction.atomic():
                    if matched:
                        EmissionsRecord.objects.bulk_update(matched, ['pm25', *SCORE_COLUMNS])
                    self.mark(facility, pollution_map.bulk_mark(report) if matched else pollution_map.empty_mark(report))
                if matched:
                    result['filled'] += 1
                    result['years'] += len(matched)
        finally:
            # Facilities commit one by one: a stop partway must not leave filled values behind cached aggregates.
            if result['filled']:
                stats.clear_caches()
        return result

    def bulk_summary(self, report, result):
        return (
            f'{report}: {result["considered"]:,} facilities checked, '
            f'{result["filled"]:,} filled from the bulk files ({result["years"]:,} years), '
            f'{result["no_match"]:,} years with no matching PM total'
        )

    def bulk_only(self, options):
        if options['limit'] is not None or options['facility'] or options['refresh']:
            raise CommandError("--bulk can't be combined with --limit, --facility or --refresh")
        report = self.find_report(options)
        try:
            result = self.fill_from_bulk(report)
        except (pollution_map.FetchError, pollution_map.ReportError) as error:
            raise CommandError(f'Could not read the bulk files: {error}')
        self.stdout.write(self.bulk_summary(report, result))

    @staticmethod
    def mark(facility, value):
        facility.pollution_map_report = value
        facility.save(update_fields=['pollution_map_report'])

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
        if options['bulk']:
            return self.bulk_only(options)
        pause = options['pause']
        report = self.find_report(options)
        queryset = self.facilities(report, options)
        first_year = EmissionsRecord.objects.aggregate(first=Min('year'))['first']
        # Only a run over every facility can publish PM2.5 as the default: not --limit, not --facility.
        full_run = options['limit'] is None and not options['facility']

        counts = {
            'fetched': 0, 'empty': 0, 'failed': 0, 'no_basin': 0, 'records_set': 0,
            'unmatched_years': 0, 'pm_mismatch': 0, 'kept': 0,
        }
        failed_geoids = []
        no_data = prior_failures = 0
        # Facilities marked `empty:report` during the current no-data streak (a stop turns them into failures).
        streak_empties = []
        last_start = None
        untried = 0
        try:
            facilities = list(queryset)
            for position, facility in enumerate(facilities):
                geoid = pollution_map.geoid(facility)
                if geoid is None:
                    counts['no_basin'] += 1
                    continue
                last_start = self.wait(pause, last_start)
                previous = facility.pollution_map_report
                try:
                    rows = pollution_map.fetch_facility(geoid, report)
                    set_count, unmatched, mismatches, kept = self.apply(facility, rows, report, first_year)
                except (pollution_map.FetchError, pollution_map.ReportError, *APPLY_ERRORS) as error:
                    counts['failed'] += 1
                    failed_geoids.append(geoid)
                    if isinstance(error, pollution_map.FetchError):
                        self.stderr.write(str(error))
                    else:
                        self.stderr.write(f'{geoid}: {error!r}')
                    # A facility already done for this report keeps its mark (a --refresh that fails
                    # must not downgrade good values).
                    if previous not in pollution_map.done_marks(report):
                        self.mark(facility, pollution_map.failed_mark(report))
                    # A facility that already failed for this report is expected to fail again: it says
                    # nothing about whether CARB is working, but a run of only those ends the retry queue.
                    if facility.prior_failed:
                        prior_failures += 1
                        if prior_failures >= MAX_CONSECUTIVE_NO_DATA:
                            untried = sum(1 for rest in facilities[position + 1:] if rest.prior_failed)
                            break
                    else:
                        prior_failures = 0
                        no_data += 1
                else:
                    if not (facility.prior_failed and not rows):
                        prior_failures = 0
                    counts['fetched'] += 1
                    counts['kept'] += kept
                    counts['records_set'] += set_count
                    counts['unmatched_years'] += unmatched
                    counts['pm_mismatch'] += mismatches
                    if rows:
                        no_data = 0
                        streak_empties = []
                    else:
                        counts['empty'] += 1
                        # Empty twice (failed before, empty now) is confirmed: it counts toward nothing.
                        if not facility.prior_failed:
                            no_data += 1
                            # A kept bulk fill isn't an empty to retry: the stop must not turn it into a failure.
                            if facility.pollution_map_report != pollution_map.bulk_mark(report):
                                streak_empties.append(facility)
                if no_data >= MAX_CONSECUTIVE_NO_DATA:
                    # The empties of this streak may be CARB failing in disguise: retry them next run.
                    for empty_facility in streak_empties:
                        self.mark(empty_facility, pollution_map.failed_mark(report))
                    raise CommandError(
                        f'{no_data} facilities in a row gave no data (last: {geoid}); CARB may be failing. Re-run to resume'
                    )
        except BaseException:
            # Committed facility values must not hide behind cached aggregates, even when the run stops early.
            if counts['fetched']:
                stats.clear_caches()
            raise

        if untried:
            self.stderr.write(
                f'{MAX_CONSECUTIVE_NO_DATA} facilities that failed before failed again in a row; '
                f'stopped retrying them with {untried:,} untried. Re-run to try others.'
            )
        bulk_result = None
        self.bulk_progress = None
        if full_run:
            try:
                try:
                    bulk_result = self.fill_from_bulk(report)
                except Exception as error:
                    # The crawl's values are committed: whatever goes wrong here, it still gets stamped.
                    self.stderr.write(f'Bulk files skipped: {error!r}')
            except BaseException:
                # A stop signal during the step: committed values must not hide behind cached aggregates.
                if counts['fetched']:
                    stats.clear_caches()
                raise
        fetchable = pollution_map.fetchable(Facility.objects)
        remaining = fetchable.exclude(pollution_map_report__in=pollution_map.done_marks(report)).count()
        failed_total = fetchable.filter(pollution_map_report=pollution_map.failed_mark(report)).count()
        # Every facility done for this report by a run over all of them is what makes PM2.5 the default;
        # a few left marked failed (retried by later runs) don't stop that.
        complete = full_run and remaining == failed_total and failed_total <= MAX_FAILED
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
            notes={**counts, 'report': report, 'remaining': remaining, 'failed_geoids': failed_geoids,
                   'complete': complete, 'last_year': last_year, 'agreement': agreement,
                   'bulk_filled': (bulk_result or self.bulk_progress or {}).get('filled', 0)},
        )
        if counts['fetched'] or complete or (bulk_result or self.bulk_progress or {}).get('filled'):
            stats.clear_caches()

        self.stdout.write(
            f'{report}: {counts["fetched"]:,} facilities fetched ({counts["empty"]:,} empty, '
            f'{counts["kept"]:,} kept as they were), {counts["failed"]:,} failed, '
            f'{counts["no_basin"]:,} without an air basin; '
            f'{counts["records_set"]:,} records set, {counts["unmatched_years"]:,} years without a record, '
            f'{counts["pm_mismatch"]:,} PM mismatches; {remaining:,} left'
        )
        if bulk_result is not None:
            self.stdout.write(self.bulk_summary(report, bulk_result))
        if failed_geoids:
            self.stdout.write(f'Failed ({len(failed_geoids)}; later runs retry them): {", ".join(failed_geoids)}')
        if complete:
            self.stdout.write('Every facility is fetched for this report: PM2.5 is now the default for years that have it.')
        if figures:
            parts = []
            for name, (rho, n) in figures.items():
                parts.append(f'{name} {"n/a" if rho is None else f"{rho:.2f}"} over {n:,}')
            self.stdout.write(f'{year} rank agreement with CARB: {", ".join(parts)}')
