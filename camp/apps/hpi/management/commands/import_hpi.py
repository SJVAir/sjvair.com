from datetime import date
from pathlib import Path

import pandas as pd
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from camp.apps.hpi.models import HPI3
from camp.apps.regions.models import Boundary, Region

DEFAULT_DIR = Path(settings.BASE_DIR) / 'datafiles' / 'hpi'

# Columns that are read but not stored.
UNSTORED_COLUMNS = {'GEO_ID', 'NAME', 'county', 'notes'}

ACTION_AREAS = [
    'economic', 'education', 'social', 'transportation',
    'neighborhood', 'housing', 'clean_enviro', 'insurance',
]
INDICATORS = [
    'abovepoverty', 'automobile', 'bachelorsed', 'censusresponse', 'commute',
    'dieselpm', 'employed', 'h20contam', 'homeownership', 'houserepair',
    'inhighschool', 'inpreschool', 'insured', 'ownsevere', 'ozone',
    'parkaccess', 'percapitaincome', 'pm25', 'rentsevere', 'retail',
    'treecanopy', 'uncrowded', 'voting',
]
DEMOGRAPHICS = {
    'latino_pct': 'pop_latino_pct',
    'white_pct': 'pop_white_pct',
    'black_pct': 'pop_black_pct',
    'asian_pct': 'pop_asian_pct',
    'multiple_pct': 'pop_multiple_pct',
    'NativeAm_pct': 'pop_native_pct',
    'PacificIsl_pct': 'pop_pacisl_pct',
    'other_pct': 'pop_other_pct',
}


def _scored_fields():
    """Columns shared by both files: score/percentile pairs plus demographics."""
    fields = {
        'pop': 'population',
        'hpi': 'hpi',
        'hpi_pctile': 'hpi_p',
        'hpi_quartile': 'hpi_quartile',
        'hpi_least_healthy_25pct': 'least_healthy_25pct',
        'version': 'source_version',
    }
    for name in ACTION_AREAS + INDICATORS:
        field = 'water_contam' if name == 'h20contam' else name
        fields[name] = field
        fields[f'{name}_pctile'] = f'{field}_p'
    fields.update(DEMOGRAPHICS)
    return fields


FIELD_MAP_2010 = {
    **_scored_fields(),
    'pctgqtract': 'pct_group_quarters',
    'UrbanType': 'urban_type',
    'LEB': 'leb',
    'LEB_pctile': 'leb_p',
}

FIELD_MAP_2020 = {
    **_scored_fields(),
    'pctgq': 'pct_group_quarters',
    'leb': 'leb',
    'leb_pctile': 'leb_p',
}

FILES = [
    ('2010', 'hpi3-2010.csv', FIELD_MAP_2010),
    ('2020', 'hpi3-2020.csv', FIELD_MAP_2020),
]

INT_FIELDS = {'population', 'hpi_quartile'}
BOOL_FIELDS = {'least_healthy_25pct'}
DATE_FIELDS = {'source_version'}
STRING_FIELDS = {'urban_type'}


def clean_value(field, value):
    """Convert a CSV cell to the model field's Python value (blank -> None, '' for strings)."""
    blank = pd.isna(value) or (isinstance(value, str) and not value.strip())
    if field in STRING_FIELDS:
        return '' if blank else str(value).strip()
    if blank:
        return None
    if field in INT_FIELDS:
        return int(float(value))
    if field in BOOL_FIELDS:
        text = str(value).strip().lower()
        if text not in ('yes', 'no'):
            raise ValueError(f'expected Yes/No for {field}, got {value!r}')
        return text == 'yes'
    if field in DATE_FIELDS:
        return date.fromisoformat(str(value).strip())
    return float(value)


def normalize_geoid(value):
    return str(value).strip().split('.')[0].zfill(11)


class Command(BaseCommand):
    help = 'Import California Healthy Places Index 3.0 from datafiles/hpi/ (2010 and 2020 census tracts).'

    def add_arguments(self, parser):
        parser.add_argument('--dir', default=str(DEFAULT_DIR), help='Directory holding hpi3-2010.csv and hpi3-2020.csv.')
        parser.add_argument('--dry-run', action='store_true', help='Report what would change and write nothing.')
        parser.add_argument('--print-columns', action='store_true', help='Print each CSV column and its target field, then exit.')

    def handle(self, *args, **options):
        directory = Path(options['dir'])
        files = []
        for version, name, field_map in FILES:
            path = directory / name
            if not path.exists():
                raise CommandError(f'Missing file: {path}')
            files.append((version, path, field_map))

        if options['print_columns']:
            for version, path, field_map in files:
                self.print_columns(version, path, field_map)
            return

        frames = []
        for version, path, field_map in files:
            df = pd.read_csv(path, dtype={'GEO_ID': str})
            missing = sorted(set(field_map) - set(df.columns))
            if missing:
                raise CommandError(f'{path.name} is missing mapped columns: {", ".join(missing)}')
            frames.append((version, df, field_map))

        for version, df, field_map in frames:
            self.save_records(version, df, field_map, dry_run=options['dry_run'])
        if options['dry_run']:
            self.stdout.write(self.style.WARNING('Dry run: nothing written.'))
        else:
            self.stdout.write(self.style.SUCCESS('Done'))

    def save_records(self, version, df, field_map, dry_run=False):
        boundary_map = {
            b.region.external_id: b
            for b in (Boundary.objects
                .filter(region__type=Region.Type.TRACT, version=version)
                .select_related('region'))
        }
        existing = set(HPI3.objects.filter(boundary__in=boundary_map.values()).values_list('boundary_id', flat=True))

        created = updated = 0
        skipped = []

        with transaction.atomic():
            for _, row in df.iterrows():
                geoid = normalize_geoid(row['GEO_ID'])
                boundary = boundary_map.get(geoid)
                if boundary is None:
                    skipped.append(geoid)
                    continue

                fields = {}
                for col, field in field_map.items():
                    try:
                        fields[field] = clean_value(field, row[col])
                    except ValueError as e:
                        raise CommandError(f'{geoid} {col}: {e}')
                if dry_run:
                    is_new = boundary.pk not in existing
                else:
                    _, is_new = HPI3.objects.update_or_create(boundary=boundary, defaults=fields)
                if is_new:
                    created += 1
                else:
                    updated += 1

        verb = 'would be ' if dry_run else ''
        self.stdout.write(
            f'  {version}: {created} {verb}created, {updated} {verb}updated, {len(skipped)} skipped (no boundary)'
        )
        if skipped:
            self.stdout.write(f'    skipped: {", ".join(skipped)}')

    def print_columns(self, version, path, field_map):
        columns = list(pd.read_csv(path, nrows=0).columns)
        self.stdout.write(f'HPI {version} columns ({path.name}):')
        for col in columns:
            mapped = field_map.get(col)
            if mapped is None:
                mapped = 'not stored' if col in UNSTORED_COLUMNS else '—'
            self.stdout.write(f'  {col:30s} → {mapped}')
