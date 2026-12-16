import csv
import tempfile
from datetime import date
from io import StringIO
from pathlib import Path

from django.conf import settings
import pytest
from django.core.management import CommandError, call_command
from django.test import TestCase

from camp.apps.hpi.management.commands.import_hpi import (
    FIELD_MAP_2010, FIELD_MAP_2020, UNSTORED_COLUMNS,
)
from camp.apps.hpi.models import HPI3

TEST_DATA = Path(__file__).parent / 'data'


class ImportHPITests(TestCase):
    fixtures = ['hpi']

    def setUp(self):
        HPI3.objects.all().delete()

    def run_import(self, **kwargs):
        out = StringIO()
        call_command('import_hpi', dir=str(TEST_DATA), stdout=out, **kwargs)
        return out.getvalue()

    def get(self, tract, version):
        return HPI3.objects.for_tract(tract).for_version(version).get()

    def test_geo_id_is_zero_padded(self):
        self.run_import()
        assert HPI3.objects.for_tract('06019000201').for_version('2020').exists()
        assert HPI3.objects.for_tract('06019000201').for_version('2010').exists()

    def test_no_score_tract_imports_nulls(self):
        self.run_import()
        record = self.get('06019000202', '2020')
        assert record.hpi is None
        assert record.hpi_p is None
        assert record.hpi_quartile is None
        assert record.least_healthy_25pct is None
        assert record.population == 3000

    def test_quartile_float_becomes_int(self):
        self.run_import()
        record = self.get('06019000201', '2010')
        assert record.hpi_quartile == 4
        assert isinstance(record.hpi_quartile, int)

    def test_yes_no_becomes_bool(self):
        self.run_import()
        assert self.get('06019000201', '2010').least_healthy_25pct is True
        assert self.get('06019000201', '2020').least_healthy_25pct is False

    def test_urban_type_2010_only(self):
        self.run_import()
        assert self.get('06019000201', '2010').urban_type == 'urban_area'
        assert not self.get('06019000201', '2020').urban_type

    def test_renamed_fields(self):
        self.run_import()
        record = self.get('06019000201', '2020')
        assert record.water_contam == 0.3
        assert record.water_contam_p == 0.5
        assert record.pop_native_pct == 0.01
        assert record.pct_group_quarters == 0.01

    def test_source_version_is_a_date(self):
        self.run_import()
        assert self.get('06019000201', '2020').source_version == date(2025, 1, 6)
        assert self.get('06019000201', '2010').source_version == date(2022, 2, 10)

    def test_tract_without_boundary_is_skipped_and_reported(self):
        output = self.run_import()
        assert not HPI3.objects.filter(boundary__region__external_id='06019999999').exists()
        assert '06019999999' in output

    def test_rerun_updates_in_place(self):
        self.run_import()
        count = HPI3.objects.count()
        sqid = self.get('06019000201', '2020').sqid

        self.run_import()
        assert HPI3.objects.count() == count
        assert self.get('06019000201', '2020').sqid == sqid

        HPI3.objects.filter(pk=self.get('06019000201', '2020').pk).update(hpi=9)
        self.run_import()
        assert HPI3.objects.count() == count
        record = self.get('06019000201', '2020')
        assert record.hpi == 0.5
        assert record.sqid == sqid

    def test_dry_run_writes_nothing(self):
        output = self.run_import(dry_run=True)
        assert HPI3.objects.count() == 0
        assert '2 would be created' in output

    def test_every_csv_column_is_mapped(self):
        for version, field_map in (('2010', FIELD_MAP_2010), ('2020', FIELD_MAP_2020)):
            path = Path(settings.BASE_DIR) / 'datafiles' / 'hpi' / f'hpi3-{version}.csv'
            with open(path, newline='') as f:
                header = next(csv.reader(f))
            unmapped = [c for c in header if c not in field_map and c not in UNSTORED_COLUMNS]
            assert unmapped == [], f'{version}: {unmapped}'
            missing = sorted(set(field_map) - set(header))
            assert missing == [], f'{version}: {missing}'

    def copy_data(self, tmp, edit=None):
        for name in ('hpi3-2010.csv', 'hpi3-2020.csv'):
            with open(TEST_DATA / name, newline='') as f:
                rows = list(csv.reader(f))
            if edit and name == 'hpi3-2020.csv':
                rows = edit(rows)
            with open(Path(tmp) / name, 'w', newline='') as f:
                csv.writer(f).writerows(rows)

    def test_missing_mapped_column_raises(self):
        def drop(rows):
            i = rows[0].index('hpi_quartile')
            return [r[:i] + r[i + 1:] for r in rows]
        with tempfile.TemporaryDirectory() as tmp:
            self.copy_data(tmp, drop)
            with pytest.raises(CommandError, match='hpi_quartile'):
                call_command('import_hpi', dir=tmp, stdout=StringIO())
        assert HPI3.objects.count() == 0

    def test_bad_value_names_tract_and_column(self):
        def corrupt(rows):
            i = rows[0].index('hpi_least_healthy_25pct')
            rows[1][i] = 'maybe'
            return rows
        with tempfile.TemporaryDirectory() as tmp:
            self.copy_data(tmp, corrupt)
            with pytest.raises(CommandError) as exc:
                call_command('import_hpi', dir=tmp, stdout=StringIO())
        assert '06019000201' in str(exc.value)
        assert 'hpi_least_healthy_25pct' in str(exc.value)

    def test_map_targets_are_model_fields(self):
        names = {f.name for f in HPI3._meta.get_fields()}
        for field_map in (FIELD_MAP_2010, FIELD_MAP_2020):
            assert set(field_map.values()) <= names
