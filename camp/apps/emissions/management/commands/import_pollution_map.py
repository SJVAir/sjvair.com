import signal

import requests

from decimal import Decimal

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.models import Max, Min, Q

from camp.apps.emissions import stats
from camp.apps.emissions.importers import pollution_map
from camp.apps.emissions.models import EmissionsRecord, Facility, SourceImport

MAX_CONSECUTIVE_FAILURES = 10
# CARB rounds PMT and PM2_5T to 0.001 t, so tiny differences aren't mismatches.
PM_ROUNDING = Decimal('0.0005')
# What one facility's bad values can raise; counted as a failed facility, never fatal.
APPLY_ERRORS = (ValueError, TypeError, KeyError, ArithmeticError)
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
        parser.add_argument('--limit', type=int, help='Fetch at most this many facilities')
        parser.add_argument('--facility', action='append', default=[], help='Facility sqid (repeatable); fetched whether or not already done')

    def find_report(self):
        try:
            response = pollution_map.requests.get(pollution_map.MAP_URL, headers=pollution_map.HEADERS, timeout=60)
            report = pollution_map.discover_report(response.text) if response.status_code == 200 else None
        except requests.RequestException:
            report = None
        if report is None:
            self.stdout.write(f'WARNING: could not read the report off the map page; using pinned {pollution_map.PINNED_REPORT}')
            return pollution_map.PINNED_REPORT
        if report != pollution_map.PINNED_REPORT:
            self.stdout.write(f'NOTE: the map page names {report}; update PINNED_REPORT (now {pollution_map.PINNED_REPORT})')
        return report

    def facilities(self, report, options):
        queryset = Facility.objects.select_related('air_district').order_by('pk')
        sqids = list(dict.fromkeys(options['facility']))
        if sqids:
            queryset = queryset.filter(sqid__in=sqids)
            found = {facility.sqid for facility in queryset}
            unknown = [sqid for sqid in sqids if sqid not in found]
            if unknown:
                raise CommandError(f'Unknown facility: {", ".join(unknown)}')
        elif not options['refresh']:
            queryset = queryset.exclude(pollution_map_report=report)
        if options['limit']:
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
        """Write one facility's values and mark it fetched. Returns (records set, unmatched years, PM mismatches)."""
        mine = {}
        for row in rows:
            if row['YEAR'] is None:
                continue
            if (str(row['CO']), row['DIS'], str(row['FACID'])) == (str(facility.county_code), facility.air_district.external_id, str(facility.facid)):
                mine[int(row['YEAR'])] = row
        records = list(facility.emissions.all())
        record_years = {record.year for record in records}
        set_count = mismatches = 0
        for record in records:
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
            EmissionsRecord.objects.bulk_update(records, ['pm25', *SCORE_COLUMNS])
            facility.pollution_map_report = report
            facility.save(update_fields=['pollution_map_report'])
        return set_count, unmatched, mismatches

    def handle(self, *args, **options):
        # A dyno restart sends SIGTERM; turn it into SystemExit so the finally below clears the caches.
        previous = signal.signal(signal.SIGTERM, self.terminate)
        try:
            return self.crawl(options)
        finally:
            signal.signal(signal.SIGTERM, previous)

    @staticmethod
    def terminate(signum, frame):
        raise SystemExit(128 + signum)

    def crawl(self, options):
        pause = options['pause']
        report = self.find_report()
        queryset = self.facilities(report, options)
        first_year = EmissionsRecord.objects.aggregate(first=Min('year'))['first']

        counts = {'fetched': 0, 'not_found': 0, 'failed': 0, 'no_basin': 0, 'records_set': 0, 'unmatched_years': 0, 'pm_mismatch': 0}
        streak = 0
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
                    set_count, unmatched, mismatches = self.apply(facility, rows, report, first_year)
                except pollution_map.ReportError as error:
                    if not counts['fetched'] and not Facility.objects.filter(pollution_map_report=report).exists():
                        raise CommandError(
                            f'{report} did not return a usable report for {geoid} ({error}); nothing was written. '
                            f'If only this facility is bad, skip it by naming others with --facility.'
                        )
                    counts['failed'] += 1
                    streak += 1
                    self.stderr.write(f'{geoid}: {error}')
                except pollution_map.FetchError as error:
                    counts['failed'] += 1
                    streak += 1
                    self.stderr.write(str(error))
                except APPLY_ERRORS as error:
                    counts['failed'] += 1
                    streak += 1
                    self.stderr.write(f'{geoid}: {error!r}')
                else:
                    streak = 0
                    counts['fetched'] += 1
                    if not rows:
                        counts['not_found'] += 1
                    counts['records_set'] += set_count
                    counts['unmatched_years'] += unmatched
                    counts['pm_mismatch'] += mismatches
                if streak >= MAX_CONSECUTIVE_FAILURES:
                    raise CommandError(f'{streak} failures in a row; re-run to resume')
        finally:
            # Committed facility values must not hide behind cached aggregates, even when the run stops early.
            if counts['fetched']:
                stats.clear_caches()

        remaining = Facility.objects.exclude(pollution_map_report=report).count()
        agreement = {}
        scored = Q(carb_cancer_score__isnull=False) | Q(carb_chronic_score__isnull=False) | Q(carb_acute_score__isnull=False)
        year = EmissionsRecord.objects.filter(scored).aggregate(year=Max('year'))['year']
        figures = {}
        if year is not None:
            figures = pollution_map.year_agreement(year)
            agreement = {'year': year, **{name: list(value) for name, value in figures.items()}}

        SourceImport.objects.create(source=pollution_map.SOURCE, version=report, notes={**counts, 'report': report, 'remaining': remaining, 'agreement': agreement})
        if not counts['fetched']:
            stats.clear_caches()

        self.stdout.write(
            f'{report}: {counts["fetched"]:,} facilities fetched ({counts["not_found"]:,} not at CARB, '
            f'{counts["failed"]:,} failed, {counts["no_basin"]:,} without an air basin), '
            f'{counts["records_set"]:,} records set, {counts["unmatched_years"]:,} years without a record, '
            f'{counts["pm_mismatch"]:,} PM mismatches; {remaining:,} left'
        )
        if figures:
            parts = []
            for name, (rho, n) in figures.items():
                parts.append(f'{name} {"n/a" if rho is None else f"{rho:.2f}"} over {n:,}')
            self.stdout.write(f'{year} rank agreement with CARB: {", ".join(parts)}')
