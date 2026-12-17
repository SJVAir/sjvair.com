from datetime import timedelta
from unittest.mock import patch
from io import StringIO

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase
from django.utils import timezone

import pytest

from camp.apps.emissions import audit
from camp.apps.emissions.importers import pollution_map
from camp.apps.emissions.models import EmissionsRecord, Facility, SourceImport, Well
from camp.apps.emissions.tests.test_wells import make_well
from camp.apps.regions.models import Region


class AuditTests(TestCase):
    """audit_emissions_imports: which imports look done, from the data they leave."""
    fixtures = ['regions.yaml', 'emissions.yaml']

    def steps(self):
        return {step.command: step for step in audit.audit()}

    def test_every_deploy_step_is_listed_in_order(self):
        commands = [step.command for step in audit.audit()]
        assert commands[0] == 'import_health_values --url'
        assert commands.index('import_ceidars --year 2024') < commands.index('clean_facility_points') < commands.index('import_icis_air')
        assert commands.index('import_mrr --year 2024 --url') < commands.index('import_cepam --year 2018') < commands.index('import_cadd --url')
        assert commands[-1] == 'import_nei --year 2023'

    def test_pollution_map_partial_until_every_facility_is_fetched(self):
        SourceImport.objects.create(source='pollution-map', version='a24_cei_facems_geoid', notes={'report': 'a24_cei_facems_geoid'})
        Facility.objects.filter(pk=1).update(pollution_map_report='a24_cei_facems_geoid')
        step = self.steps()['import_pollution_map']
        assert step.status == audit.PARTIAL and step.fix == 'python manage.py import_pollution_map'
        assert any('2 facilities not fetched yet' in note for note in step.notes)

    def test_pollution_map_needs_a_full_run_even_when_every_facility_holds_the_report(self):
        report = 'a24_cei_facems_geoid'
        Facility.objects.update(pollution_map_report=report)
        SourceImport.objects.create(source='pollution-map', version=report, notes={'report': report, 'complete': False})
        step = self.steps()['import_pollution_map']
        assert step.status == audit.PARTIAL and step.fix == 'python manage.py import_pollution_map'
        assert any('full run' in note for note in step.notes)

    def test_pollution_map_ok_after_a_full_run(self):
        report = 'a24_cei_facems_geoid'
        Facility.objects.update(pollution_map_report=report)
        SourceImport.objects.create(source='pollution-map', version=report, notes={'report': report, 'complete': True})
        # A later partial run doesn't undo it.
        SourceImport.objects.create(source='pollution-map', version=report, notes={'report': report, 'complete': False})
        step = self.steps()['import_pollution_map']
        assert step.status == audit.OK and '3/3 facilities fetched for a24_cei_facems_geoid (3 with rows, 0 from bulk files, 0 empty), 0 failed' in step.found

    def test_pollution_map_ok_with_a_few_failed_facilities_listed(self):
        report = 'a24_cei_facems_geoid'
        Facility.objects.update(pollution_map_report=report)
        Facility.objects.filter(pk=2).update(pollution_map_report=f'failed:{report}')
        geoid = pollution_map.geoid(Facility.objects.get(pk=2))
        SourceImport.objects.create(source='pollution-map', version=report, notes={'report': report, 'complete': True})
        step = self.steps()['import_pollution_map']
        assert step.status == audit.OK and any(geoid in note for note in step.notes)

    def test_pollution_map_partial_with_more_failed_facilities_than_allowed(self):
        report = 'a24_cei_facems_geoid'
        Facility.objects.update(pollution_map_report=report)
        with patch.object(audit, 'MAX_FAILED', 0):
            Facility.objects.filter(pk=2).update(pollution_map_report=f'failed:{report}')
            SourceImport.objects.create(source='pollution-map', version=report, notes={'report': report, 'complete': True})
            step = self.steps()['import_pollution_map']
        assert step.status == audit.PARTIAL and step.fix == 'python manage.py import_pollution_map'

    def test_pollution_map_partial_when_a_facility_is_unfetched_even_after_a_complete_run(self):
        report = 'a24_cei_facems_geoid'
        Facility.objects.update(pollution_map_report=report)
        Facility.objects.filter(pk=2).update(pollution_map_report='')
        SourceImport.objects.create(source='pollution-map', version=report, notes={'report': report, 'complete': True})
        assert self.steps()['import_pollution_map'].status == audit.PARTIAL

    def test_pollution_map_warns_when_too_many_answers_were_empty(self):
        report = 'a24_cei_facems_geoid'
        Facility.objects.update(pollution_map_report=report)
        Facility.objects.filter(pk=2).update(pollution_map_report=f'empty:{report}')
        SourceImport.objects.create(source='pollution-map', version=report, notes={'report': report, 'complete': True})
        step = self.steps()['import_pollution_map']
        assert step.status == audit.NEEDED and step.fix == 'python manage.py import_pollution_map --bulk'
        assert any("fill them from CARB's bulk files first" in note and '33% of the answers were empty (over 5%)' in note for note in step.notes)
        assert any('if that fills nothing, check a few at CARB and rerun with --refresh' in note for note in step.notes)
        with patch.object(audit, 'EMPTY_WARN_SHARE', 0.5):
            assert self.steps()['import_pollution_map'].status == audit.OK

    def test_pollution_map_counts_bulk_marks(self):
        report = 'a24_cei_facems_geoid'
        plant = Facility.objects.get(pk=1)
        for facid in range(100, 110):
            Facility.objects.create(
                name=f'COPY {facid}', county_code=10, air_district=plant.air_district, facid=facid,
                metadata_year=2024, point=plant.point,
            )
        total = Facility.objects.count()
        SourceImport.objects.create(source='pollution-map', version=report, notes={'report': report, 'complete': True})

        def mark(bulk, empty):
            ids = list(Facility.objects.order_by('pk').values_list('pk', flat=True))
            Facility.objects.update(pollution_map_report=report)
            Facility.objects.filter(pk__in=ids[:bulk]).update(pollution_map_report=f'bulk:{report}')
            Facility.objects.filter(pk__in=ids[bulk:bulk + empty]).update(pollution_map_report=f'empty:{report}')

        mark(bulk=6, empty=0)
        step = self.steps()['import_pollution_map']
        assert step.status == audit.OK
        assert f'({total - 6} with rows, 6 from bulk files, 0 empty)' in step.found
        mark(bulk=0, empty=total - 1)
        assert self.steps()['import_pollution_map'].status == audit.NEEDED

    def pollution_map_population(self, copies):
        report = 'a24_cei_facems_geoid'
        plant = Facility.objects.get(pk=1)
        for facid in range(100, 100 + copies):
            Facility.objects.create(
                name=f'COPY {facid}', county_code=10, air_district=plant.air_district, facid=facid,
                metadata_year=2024, point=plant.point,
            )
        SourceImport.objects.create(source='pollution-map', version=report, notes={'report': report, 'complete': True})
        ids = list(Facility.objects.order_by('pk').values_list('pk', flat=True))
        Facility.objects.update(pollution_map_report=report)
        return report, ids

    def test_pollution_map_bulk_counts_in_the_share_denominator_only(self):
        report, ids = self.pollution_map_population(18)
        assert len(ids) == 21
        Facility.objects.filter(pk__in=ids[:6]).update(pollution_map_report=f'bulk:{report}')
        Facility.objects.filter(pk=ids[6]).update(pollution_map_report=f'empty:{report}')
        # 1 empty of 21 fetched is 4.8%; with bulk out of the denominator it would be 1 of 15, 6.7%.
        assert self.steps()['import_pollution_map'].status == audit.OK
        Facility.objects.filter(pk__in=ids[6:8]).update(pollution_map_report=f'empty:{report}')
        # 2 of 21 is 9.5%; bulk marks exist, so the fix is a refetch, not --bulk.
        step = self.steps()['import_pollution_map']
        assert step.status == audit.NEEDED and step.fix == 'python manage.py import_pollution_map --refresh'
        assert any('--refresh' in note and '10% of the answers were empty (over 5%)' in note for note in step.notes)

    def test_pollution_map_ignores_old_stamp_notes(self):
        report = 'a24_cei_facems_geoid'
        Facility.objects.update(pollution_map_report=report)
        for failed in (3, ['99_X_Y_1']):
            SourceImport.objects.create(source='pollution-map', version=report, notes={'report': report, 'complete': True, 'failed': failed})
            step = self.steps()['import_pollution_map']
            assert step.status == audit.OK and not step.notes, failed

    def test_pollution_map_reports_on_the_newest_release_marked_even_without_its_stamp(self):
        old, new = 'a24_cei_facems_geoid', 'a25_cei_facems_geoid'
        Facility.objects.update(pollution_map_report=old)
        SourceImport.objects.create(source='pollution-map', version=old, notes={'report': old, 'complete': True})
        Facility.objects.filter(pk=1).update(pollution_map_report=new)
        Facility.objects.filter(pk=2).update(pollution_map_report=f'failed:{new}')
        step = self.steps()['import_pollution_map']
        assert step.status == audit.PARTIAL and 'for a25_cei_facems_geoid (1 with rows' in step.found

    def test_pollution_map_all_failed_is_missing_but_names_the_failures(self):
        report = 'a24_cei_facems_geoid'
        Facility.objects.filter(pk=1).update(pollution_map_report=f'failed:{report}')
        geoid = pollution_map.geoid(Facility.objects.get(pk=1))
        step = self.steps()['import_pollution_map']
        assert step.status == audit.MISSING and any(geoid in note for note in step.notes)

    def test_pollution_map_lists_at_most_ten_failed_facilities(self):
        report = 'a24_cei_facems_geoid'
        plant = Facility.objects.get(pk=1)
        for facid in range(100, 115):
            Facility.objects.create(
                name=f'COPY {facid}', county_code=10, air_district=plant.air_district, facid=facid,
                metadata_year=2024, point=plant.point, pollution_map_report=f'failed:{report}',
            )
        Facility.objects.filter(pk=1).update(pollution_map_report=report)
        step = self.steps()['import_pollution_map']
        note = next(note for note in step.notes if note.startswith('failed'))
        assert note.startswith('failed (15): ') and note.endswith('…and 5 more') and note.count('10_SJV_SJU_') == 10

    def test_pollution_map_missing_without_any_fetch(self):
        step = self.steps()['import_pollution_map']
        assert step.status == audit.MISSING and '0/3 facilities fetched for no release' in step.found

    def test_the_year_step_suggests_the_bare_command_only_while_facilities_are_unfetched(self):
        EmissionsRecord.objects.update(pm25=None)
        report = 'a24_cei_facems_geoid'
        SourceImport.objects.create(source='pollution-map', version=report, notes={'report': report})
        Facility.objects.filter(pk=1).update(pollution_map_report=report)
        assert self.steps()['  PM2.5 2024'].fix == 'python manage.py import_pollution_map'
        Facility.objects.update(pollution_map_report=report)
        step = self.steps()['  PM2.5 2024']
        assert step.status == audit.MISSING and step.fix == 'python manage.py import_pollution_map --refresh'

    def test_pollution_map_year_reports_rank_agreement(self):
        EmissionsRecord.objects.filter(year=2024).update(pm25=1)
        with patch.object(pollution_map, 'year_agreement', return_value={'cancer': (0.84, 512), 'chronic': (0.79, 300), 'acute': (0.61, 5)}):
            step = self.steps()['  PM2.5 2024']
        assert any('cancer 0.84 over 512' in note for note in step.notes)
        assert not any('ACUTE_SCORE' in note for note in step.notes)  # 5 pairs: no verdict

    def test_low_rank_agreement_is_partial(self):
        EmissionsRecord.objects.filter(year=2024).update(pm25=1)
        with patch.object(pollution_map, 'year_agreement', return_value={'cancer': (0.42, 512), 'chronic': (0.9, 300), 'acute': (None, 0)}):
            step = self.steps()['  PM2.5 2024']
        assert step.status == audit.PARTIAL and any('0.42 < 0.7' in note for note in step.notes)
        assert any('acute n/a over 0' in note for note in step.notes)

    def test_pollution_map_comes_after_the_point_cleanup(self):
        commands = [step.command for step in audit.audit()]
        assert commands.index('clean_facility_points') < commands.index('import_pollution_map') < commands.index('  PM2.5 2024') < commands.index('import_icis_air')

    def test_a_year_with_some_counties_is_partial(self):
        # The fixture's facilities sit in Fresno and Kern only.
        counties = set(Facility.objects.values_list('county__slug', flat=True))
        year = max(audit.CEIDARS_YEARS)
        for facility in Facility.objects.all():
            EmissionsRecord.objects.get_or_create(facility=facility, year=year)
        step = self.steps()[f'import_ceidars --year {year}']
        assert step.status == audit.PARTIAL and f'{len(counties)}/8 counties' in step.found
        assert step.fix == f'python manage.py import_ceidars --year {year}' and 'no rows for:' in step.notes[0]

    def test_a_scheduled_import_goes_stale(self):
        kern = Region.objects.get(type=Region.Type.COUNTY, slug='kern')
        assert self.steps()['import_wells'].status == audit.MISSING
        make_well('0402900001', (-119.02, 35.37), kern)
        stamp = SourceImport.objects.create(source='wellstar')
        assert self.steps()['import_wells'].status == audit.OK
        SourceImport.objects.filter(pk=stamp.pk).update(imported_at=timezone.now() - timedelta(days=30))
        step = self.steps()['import_wells']
        assert step.status == audit.STALE and step.fix == 'python manage.py import_wells'

    def test_the_command_lists_what_to_run(self):
        out = StringIO()
        call_command('audit_emissions_imports', stdout=out)
        text = out.getvalue()
        assert 'MISSING  import_cadd --url' in text and 'steps look done.' in text
        fixes = text[text.index('To finish, in this order:'):]
        # In the deploy's order, each once, the cache clear last.
        assert fixes.index('import_icis_air') < fixes.index('import_cadd --url') < fixes.index('import_wells') < fixes.index('cache.clear()')
        assert fixes.count('import_cadd --url') == 1
        with pytest.raises(CommandError):
            call_command('audit_emissions_imports', '--strict', stdout=StringIO())
