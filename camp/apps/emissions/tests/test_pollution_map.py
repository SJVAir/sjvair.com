import json
import signal
from decimal import Decimal
from io import StringIO
from unittest.mock import MagicMock, patch

from django.core.cache import cache
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import DatabaseError
from django.test import TestCase

import pytest

from camp.apps.emissions.importers import pollution_map
from camp.apps.emissions.management.commands.import_pollution_map import MAX_CONSECUTIVE_NO_DATA, MAX_FAILED
from camp.apps.emissions import audit, stats
from camp.apps.emissions.models import EmissionsRecord, Facility, SourceImport
from camp.apps.regions.models import Region

REPORT = 'a24_cei_facems_geoid'
HEADER = (
    '["FAC_ID","YEAR","CO","CON","FACID","AB","ABN","DIS","DISN","FNAME","FSTREET","FCITY","FZIP","LAT","LON",'
    '"FSIC","SICN","TOGT","ROGT","VOCT","COT","NOXT","SOXT","PMT","PM10T","PM2_5T","NH3T","BENZENE","BUTADIENE",'
    '"CHROMIUM_HEXAVALENT","DIESEL_PM","FORMALDEHYDE","HYDROCHLORIC_ACID","HYDROGEN_SULFIDE","NICKEL","TOTAL_EMS",'
    '"CNT_POL","ACUTE_SCORE","CHRON_SCORE","CANC_SCORE","GEOID"]'
)
ROW_2024 = (
    '[999999,2024,10,"Fresno",1,"SJV","San Joaquin Valley","SJU","San Joaquin Valley APCD","Four Bar C Farms Inc",'
    '"10616 S West Ave","Fresno",93706,36.580023,-119.825401,723,"Crop Preparation Svcs For Mkt",.716,.315,.315,'
    '1.548,.372,1.865,.235,.12,.074,null,.21721,null,.00038,null,.464,null,null,.00607,102.37005843,55,.01972,'
    '.94039,1.31142,"10_SJV_SJU_1"]'
)
ROW_2023 = (
    '[999999,2023,10,"Fresno",1,"SJV","San Joaquin Valley","SJU","San Joaquin Valley APCD","Four Bar C Farms Inc",'
    '"10616 S West Ave","Fresno",93706,36.580023,-119.825401,723,"Crop Preparation Svcs For Mkt",2.231,.982,.982,'
    '6.37,1.673,3.3,.492,.377,null,null,.66268,null,.00038,null,1.4082,null,null,.00602,149.67666775,34,.03601,'
    '.95247,1.51933,"10_SJV_SJU_1"]'
)
BODY = f'([\n{HEADER},\n{ROW_2024},\n{ROW_2023}\n]);\n'
EMPTY = f'([\n{HEADER}\n]);'
BROKEN = '([\n]\n]);'
INDEX = (
    '<html><script>\n'
    "// var url = '...?rpt=a23_cei_facems_geoid';\n"
    "var url = '...?rpt=a24_cei_facems_geoid';\n"
    '</script>\n'
    "<!-- old: rpt=a25_cei_facems_geoid -->\n"
    "var a = './data/a24_facemsall2026_06_01a.txt';\n"
    "var b = './data/a24_facemsone_oilgastable.txt';\n"
)


class ClientTests(TestCase):
    fixtures = ['regions.yaml', 'emissions.yaml']

    def test_discover_report(self):
        assert pollution_map.discover_report(INDEX) == 'a24_cei_facems_geoid'
        assert pollution_map.discover_report('// rpt=a24_cei_facems_geoid\n/* rpt=a23_cei_facems_geoid */') is None

    def test_facility_url(self):
        plant = Facility.objects.get(pk=1)
        assert pollution_map.geoid(plant) == '10_SJV_SJU_1'
        assert pollution_map.facility_url('10_SJV_SJU_1', 'a24_cei_facems_geoid') == (
            "https://www.arb.ca.gov/app/json/json03.php?geoid=%2710_SJV_SJU_1%27&rpt=a24_cei_facems_geoid&json=y")
        assert pollution_map.geoid(Facility.objects.get(pk=3)) == '15_MD_KER_2'

    def test_parse_response(self):
        rows = pollution_map.parse_response(BODY)
        assert [row['YEAR'] for row in rows] == [2024, 2023]
        assert rows[0]['PM2_5T'] == Decimal('0.074') and rows[0]['CANC_SCORE'] == Decimal('1.31142')
        assert rows[1]['PM2_5T'] is None
        assert pollution_map.parse_response('  ' + EMPTY + '\n') == []

    def test_leading_dot_inside_strings_is_left_alone(self):
        rows = pollution_map.parse_response(BODY.replace('"Four Bar C Farms Inc"', '"A,.5 Co"'))
        assert rows[0]['FNAME'] == 'A,.5 Co'

    def test_ragged_row_is_a_report_error(self):
        ragged = f'([\n{HEADER},\n[2024, 10]\n]);'
        with pytest.raises(pollution_map.ReportError):
            pollution_map.parse_response(ragged)

    def test_php_escaped_apostrophe_is_accepted(self):
        rows = pollution_map.parse_response(BODY.replace('"Four Bar C Farms Inc"', '"Reno\\\'S Mega Mart"'))
        assert rows[0]['FNAME'] == "Reno'S Mega Mart"

    def test_raw_control_characters_in_a_name_are_accepted(self):
        rows = pollution_map.parse_response(BODY.replace('"Four Bar C Farms Inc"', '"Four\tBar\nFarms"'))
        assert rows[0]['FNAME'] == 'Four\tBar\nFarms'

    def test_escaped_backslashes_come_in_pairs(self):
        # An escaped backslash followed by an escaped apostrophe, and a name ending in an escaped backslash.
        rows = pollution_map.parse_response(BODY.replace('"Four Bar C Farms Inc"', r'"A\\\'s"', 1))
        assert rows[0]['FNAME'] == "A\\'s"
        rows = pollution_map.parse_response(BODY.replace('"Four Bar C Farms Inc"', r'"Path\\"', 1))
        assert rows[0]['FNAME'] == 'Path\\'

    def test_nan_and_infinity_are_report_errors(self):
        for constant in ('NaN', 'Infinity', '-Infinity'):
            with pytest.raises(pollution_map.ReportError):
                pollution_map.parse_response(BODY.replace('.074', constant, 1))

    def test_broken_body_is_a_report_error(self):
        for text in (BROKEN, '<html>error</html>', '([["YEAR","CO"]]);'):
            with pytest.raises(pollution_map.ReportError):
                pollution_map.parse_response(text)

    def test_fetch_sends_a_browser_user_agent(self):
        with patch.object(pollution_map.requests, 'get', return_value=MagicMock(status_code=200, text=BODY)) as get:
            assert len(pollution_map.fetch_facility('10_SJV_SJU_1', 'a24_cei_facems_geoid')) == 2
        assert 'Chrome' in get.call_args.kwargs['headers']['User-Agent']

    def test_fetch_retries_then_raises(self):
        busy = MagicMock(status_code=503, text='', headers={})
        with patch.object(pollution_map.requests, 'get', return_value=busy) as get, \
                patch.object(pollution_map.time, 'sleep') as sleep:
            with pytest.raises(pollution_map.FetchError):
                pollution_map.fetch_facility('10_SJV_SJU_1', 'a24_cei_facems_geoid')
        assert get.call_count == 5 and [c.args[0] for c in sleep.call_args_list] == [5, 15, 45, 135]

    def test_fetch_honors_retry_after_and_recovers(self):
        limited = MagicMock(status_code=429, text='', headers={'Retry-After': '30'})
        ok = MagicMock(status_code=200, text=BODY, headers={})
        with patch.object(pollution_map.requests, 'get', side_effect=[limited, ok]), \
                patch.object(pollution_map.time, 'sleep') as sleep:
            assert len(pollution_map.fetch_facility('10_SJV_SJU_1', 'a24_cei_facems_geoid')) == 2
        assert sleep.call_args.args[0] == 30

    def test_retry_after_is_capped(self):
        limited = MagicMock(status_code=429, text='', headers={'Retry-After': '86400'})
        ok = MagicMock(status_code=200, text=BODY, headers={})
        with patch.object(pollution_map.requests, 'get', side_effect=[limited, ok]), \
                patch.object(pollution_map.time, 'sleep') as sleep:
            pollution_map.fetch_facility('10_SJV_SJU_1', 'a24_cei_facems_geoid')
        assert sleep.call_args.args[0] == 600

    def test_fetch_non_retryable_status_fails_at_once(self):
        gone = MagicMock(status_code=404, text='', headers={})
        with patch.object(pollution_map.requests, 'get', return_value=gone) as get, \
                patch.object(pollution_map.time, 'sleep') as sleep:
            with pytest.raises(pollution_map.FetchError):
                pollution_map.fetch_facility('10_SJV_SJU_1', 'a24_cei_facems_geoid')
        assert get.call_count == 1 and sleep.call_count == 0

    def test_fetch_retries_connection_errors(self):
        ok = MagicMock(status_code=200, text=BODY, headers={})
        with patch.object(pollution_map.requests, 'get',
                          side_effect=[pollution_map.requests.ConnectionError('boom'), ok]), \
                patch.object(pollution_map.time, 'sleep') as sleep:
            assert len(pollution_map.fetch_facility('10_SJV_SJU_1', 'a24_cei_facems_geoid')) == 2
        assert sleep.call_args.args[0] == 5

    def test_rank_agreement(self):
        assert pollution_map.rank_agreement({1: 1, 2: 2, 3: 3}, {1: 10, 2: 20, 3: 30}) == (1.0, 3)
        rho, n = pollution_map.rank_agreement({1: 1, 2: 2, 3: 3, 4: 0}, {1: 30, 2: 20, 3: 10, 4: 5})
        assert (round(rho, 6), n) == (-1.0, 3)
        assert pollution_map.rank_agreement({1: 1}, {1: 1}) == (None, 1)
        assert pollution_map.rank_agreement({1: 1, 2: 2, 3: 3, 4: None}, {1: 1, 2: 2, 3: 3, 4: 4}) == (1.0, 3)
        assert pollution_map.rank_agreement({1: 1, 2: 2, 3: 3, 4: 4}, {1: 1, 2: 2, 3: 3, 4: None}) == (1.0, 3)
        assert pollution_map.rank_agreement({1: 1, 2: 1, 3: 1}, {1: 1, 2: 2, 3: 3})[0] is None

FACEMSALL_HEADER = '"YEAR","FAC_ID","GEOID","PM","PM2_5","CANC_SCORE","CHRON_SCORE","ACUTE_SCORE"\n'
OILGAS_HEADER = '"FAC_ID","YEAR","CO","AB","DIS","FACID","PMT","PM2_5T","CANC_SCORE","CHRON_SCORE","ACUTE_SCORE"\n'
BULK_INDEX = (
    '<html><script>\n'
    "var a = './data/a24_facemsall2026_06_01a.txt';\n"
    "var b = './data/a24_facemsone_oilgastable.txt';\n"
    '</script>\n'
)
FACEMSALL_URL = pollution_map.MAP_URL + 'data/a24_facemsall2026_06_01a.txt'
OILGAS_URL = pollution_map.MAP_URL + 'data/a24_facemsone_oilgastable.txt'


class BulkClientTests(TestCase):
    report = 'a24_cei_facems_geoid'

    def test_discover_bulk_files_picks_newest_for_the_release(self):
        html = (
            "./data/a23_facemsall2025_11_18a.txt\n./data/a24_facemsall2026_01_02a.txt\n"
            "./data/a24_facemsall2026_06_01a.txt\n// ./data/a24_facemsall2026_09_09a.txt\n"
            "./data/a24_facemsone_oilgastable.txt\n./data/a23_facemsone_oilgastable.txt\n"
        )
        assert pollution_map.discover_bulk_files(html, self.report) == (
            pollution_map.MAP_URL + 'data/a24_facemsall2026_06_01a.txt',
            pollution_map.MAP_URL + 'data/a24_facemsone_oilgastable.txt',
        )

    def test_discover_bulk_files_missing_is_none(self):
        assert pollution_map.discover_bulk_files('<html></html>', self.report) == (None, None)

    def test_parse_bulk_facemsall(self):
        text = (
            FACEMSALL_HEADER
            + '"2024","1","2024_15_SJV_SJU_2076","20.1","16.798","1.5","",""\n'
            + '"2024","2","2024_54_SJV_SJU_","1","1","","",""\n'
        )
        rows = pollution_map.parse_bulk(text, 'facemsall')
        assert len(rows) == 1
        row = rows[0]
        assert row['GEOID'] == '15_SJV_SJU_2076'
        assert row['YEAR'] == 2024
        assert row['PMT'] == Decimal('20.1')
        assert row['PM2_5T'] == Decimal('16.798')
        assert row['CHRON_SCORE'] is None

    def test_parse_bulk_oilgas(self):
        text = OILGAS_HEADER + '"104012",2024,15,"SJV","SJU",1547,40.0,32.931,,,\n'
        row = pollution_map.parse_bulk(text, 'oilgas')[0]
        assert row['GEOID'] == '15_SJV_SJU_1547'
        assert row['PM2_5T'] == Decimal('32.931')

    def test_parse_bulk_missing_column_is_a_report_error(self):
        with pytest.raises(pollution_map.ReportError):
            pollution_map.parse_bulk('"YEAR","GEOID"\n"2024","2024_1_A_B_2"\n', 'facemsall')

    def test_parse_bulk_short_row_is_a_report_error(self):
        with pytest.raises(pollution_map.ReportError):
            pollution_map.parse_bulk(FACEMSALL_HEADER + '"2024","1"\n', 'facemsall')

    def test_decode_never_raises_on_undefined_cp1252_bytes(self):
        assert pollution_map._decode(b'a\x81b') is not None

    def test_parse_bulk_bad_number_is_a_report_error(self):
        text = FACEMSALL_HEADER + '"2024","1","2024_15_SJV_SJU_2076","20.1","abc","","",""\n'
        with pytest.raises(pollution_map.ReportError):
            pollution_map.parse_bulk(text, 'facemsall')

    def serve(self, page, facemsall, oilgas):
        def fake(url, headers=None, timeout=None):
            if url == pollution_map.MAP_URL:
                return MagicMock(status_code=200, text=page, headers={})
            body = facemsall if 'facemsall' in url else oilgas
            return MagicMock(status_code=200, content=body.encode(), text=body, headers={})
        return patch.object(pollution_map.requests, 'get', side_effect=fake)

    def test_fetch_bulk_indexes_both_files_facemsall_first(self):
        facemsall = FACEMSALL_HEADER + '"2024","1","2024_15_SJV_SJU_1547","40","30","","",""\n'
        oilgas = OILGAS_HEADER + '"104012",2024,15,"SJV","SJU",1547,40.0,32.931,,,\n'
        with self.serve(BULK_INDEX, facemsall, oilgas):
            rows = pollution_map.fetch_bulk(self.report)[('15_SJV_SJU_1547', 2024)]
        assert len(rows) == 2
        assert rows[0]['PM2_5T'] == Decimal('30')

    def test_fetch_bulk_missing_file_is_a_fetch_error(self):
        page = "./data/a24_facemsall2026_06_01a.txt\n"
        with self.serve(page, FACEMSALL_HEADER, OILGAS_HEADER):
            with pytest.raises(pollution_map.FetchError):
                pollution_map.fetch_bulk(self.report)

    def test_done_marks_include_bulk(self):
        assert pollution_map.bulk_mark(self.report) in pollution_map.done_marks(self.report)
        assert pollution_map.mark_report('bulk:' + self.report) == self.report


COLUMNS = json.loads(HEADER)


def make_row(co, ab, dis, facid, year, pmt, pm25, scores=(.02, .94, 1.3)):
    values = dict.fromkeys(COLUMNS)
    values.update(
        YEAR=year, CO=co, AB=ab, DIS=dis, FACID=facid, PMT=pmt, PM2_5T=pm25,
        ACUTE_SCORE=scores[0], CHRON_SCORE=scores[1], CANC_SCORE=scores[2],
        GEOID=f'{co}_{ab}_{dis}_{facid}',
    )
    return json.dumps([values[column] for column in COLUMNS])


def make_body(rows):
    return f'([\n{HEADER}' + ''.join(f',\n{row}' for row in rows) + '\n]);\n'


class ImportCommandTests(TestCase):
    fixtures = ['regions.yaml', 'emissions.yaml']

    def setUp(self):
        self.index = INDEX
        self.map_failures = 0
        self.statuses = {}
        self.later_bodies = {}
        self.bulk_bodies = {}
        self.bulk_status = 200
        self.requests = []
        self.specs = {
            '10_SJV_SJU_1': [
                (10, 'SJV', 'SJU', 1, 2024, 1.0, .9),
                (10, 'SJV', 'SJU', 1, 2023, .8, .7),
                (10, 'SJV', 'SJU', 1, 2019, 3.0, 2.0),
            ],
            '15_MD_KER_2': [
                (15, 'MD', 'KER', 2, 2024, 20.0, 15.0),
                (15, 'MD', 'KER', 2, 2023, 18.0, 13.0),
            ],
            '15_SJV_SJU_2': [],
        }
        self.bodies = {key: self.body_for(key) for key in self.specs}
        patchers = [
            patch.object(pollution_map.requests, 'get', side_effect=self.fake_get),
            patch.object(pollution_map.time, 'sleep'),
        ]
        for patcher in patchers:
            patcher.start()
            self.addCleanup(patcher.stop)

    def body_for(self, geoid, without_year=None):
        return make_body([
            make_row(*spec) for spec in self.specs[geoid] if spec[4] != without_year
        ])

    def body_without_year(self, geoid, year):
        return self.body_for(geoid, without_year=year)

    def fake_get(self, url, headers=None, timeout=None):
        self.requests.append(url)
        if url == pollution_map.MAP_URL:
            if self.map_failures:
                self.map_failures -= 1
                return MagicMock(status_code=503, text='', headers={})
            return MagicMock(status_code=200, text=self.index, headers={})
        if 'facemsall' in url or 'oilgastable' in url:
            kind = 'facemsall' if 'facemsall' in url else 'oilgas'
            body = self.bulk_bodies.get(kind, FACEMSALL_HEADER if kind == 'facemsall' else OILGAS_HEADER)
            return MagicMock(status_code=self.bulk_status, text=body, content=body.encode(), headers={})
        geoid = url.split('geoid=%27')[1].split('%27')[0]
        status = self.statuses.get(geoid, 200)
        if geoid in self.later_bodies and self.facility_requests().count(geoid) > 1:
            return MagicMock(status_code=status, text=self.later_bodies[geoid], headers={})
        return MagicMock(status_code=status, text=self.bodies.get(geoid, EMPTY), headers={})

    def requested_urls(self):
        return list(self.requests)

    def bulk_requests(self):
        return [url for url in self.requests if 'facemsall' in url or 'oilgastable' in url]

    def facility_requests(self):
        return [url.split('geoid=%27')[1].split('%27')[0] for url in self.requests if 'geoid=' in url]

    def run_command(self, **options):
        out = StringIO()
        self.err = StringIO()
        options.setdefault('pause', 0)
        call_command('import_pollution_map', stdout=out, stderr=self.err, **options)
        return out.getvalue()

    def test_sets_pm25_and_scores_and_stamps(self):
        self.run_command()
        record = EmissionsRecord.objects.get(facility_id=1, year=2024)
        assert record.pm25 == Decimal('0.9') and record.carb_cancer_score is not None
        assert EmissionsRecord.objects.get(facility_id=1, year=2023).pm25 == Decimal('0.7')
        notes = SourceImport.objects.get(source=pollution_map.SOURCE).notes
        assert (notes['report'], notes['fetched'], notes['empty'], notes['unmatched_years']) == ('a24_cei_facems_geoid', 3, 1, 1)
        assert notes['pm_mismatch'] == 0 and notes['failed'] == 0 and notes['failed_geoids'] == [] and notes['remaining'] == 0
        assert set(Facility.objects.values_list('pollution_map_report', flat=True)) == {'a24_cei_facems_geoid', 'empty:a24_cei_facems_geoid'}

    def test_output_summary(self):
        out = self.run_command()
        assert 'a24_cei_facems_geoid: 3 facilities fetched (1 empty, 0 kept as they were), 0 failed, 0 without an air basin' in out
        assert '0 PM mismatches; 0 left' in out
        assert 'rank agreement with CARB' in out

    def test_never_creates(self):
        before = (Facility.objects.count(), EmissionsRecord.objects.count())
        self.run_command()
        assert (Facility.objects.count(), EmissionsRecord.objects.count()) == before

    def test_pm_mismatch_is_counted(self):
        self.specs['10_SJV_SJU_1'][1] = (10, 'SJV', 'SJU', 1, 2023, 2.0, .7)
        self.bodies['10_SJV_SJU_1'] = self.body_for('10_SJV_SJU_1')
        self.run_command()
        assert SourceImport.objects.get(source=pollution_map.SOURCE).notes['pm_mismatch'] == 1

    def test_pm_rounding_is_not_a_mismatch(self):
        EmissionsRecord.objects.filter(facility_id=1, year=2023).update(pm=Decimal('0.0000845'))
        self.specs['10_SJV_SJU_1'][1] = (10, 'SJV', 'SJU', 1, 2023, 0, .7)
        self.bodies['10_SJV_SJU_1'] = self.body_for('10_SJV_SJU_1')
        self.run_command()
        assert SourceImport.objects.get(source=pollution_map.SOURCE).notes['pm_mismatch'] == 0

    def test_real_pm_difference_is_a_mismatch(self):
        EmissionsRecord.objects.filter(facility_id=1, year=2023).update(pm=Decimal('1.0'))
        self.specs['10_SJV_SJU_1'][1] = (10, 'SJV', 'SJU', 1, 2023, 1.5, .7)
        self.bodies['10_SJV_SJU_1'] = self.body_for('10_SJV_SJU_1')
        self.run_command()
        assert SourceImport.objects.get(source=pollution_map.SOURCE).notes['pm_mismatch'] == 1

    def test_row_with_null_year_is_skipped(self):
        self.specs['10_SJV_SJU_1'].append((10, 'SJV', 'SJU', 1, None, 5.0, 4.0))
        self.bodies['10_SJV_SJU_1'] = self.body_for('10_SJV_SJU_1')
        self.run_command()
        assert EmissionsRecord.objects.get(facility_id=1, year=2024).pm25 == Decimal('0.9')
        assert SourceImport.objects.get(source=pollution_map.SOURCE).notes['failed'] == 0

    def test_non_numeric_value_fails_only_that_facility(self):
        self.specs['10_SJV_SJU_1'][0] = (10, 'SJV', 'SJU', 1, 2024, 1.0, 'abc')
        self.bodies['10_SJV_SJU_1'] = self.body_for('10_SJV_SJU_1')
        before = EmissionsRecord.objects.get(facility_id=1, year=2024).pm25
        self.run_command()
        assert Facility.objects.get(pk=1).pollution_map_report == 'failed:a24_cei_facems_geoid'
        assert EmissionsRecord.objects.get(facility_id=1, year=2024).pm25 == before
        assert Facility.objects.get(pk=3).pollution_map_report == 'a24_cei_facems_geoid'
        assert '10_SJV_SJU_1' in self.err.getvalue()
        assert SourceImport.objects.get(source=pollution_map.SOURCE).notes['failed'] == 1

    def test_rows_for_another_facility_are_ignored(self):
        self.specs['10_SJV_SJU_1'].append((11, 'SJV', 'SJU', 1, 2024, 5.0, 4.0))
        self.bodies['10_SJV_SJU_1'] = self.body_for('10_SJV_SJU_1')
        self.run_command()
        assert EmissionsRecord.objects.get(facility_id=1, year=2024).pm25 == Decimal('0.9')

    def test_resume_skips_fetched_facilities(self):
        self.run_command(limit=1)
        self.run_command()
        assert self.facility_requests() == ['10_SJV_SJU_1', '15_SJV_SJU_2', '15_MD_KER_2']

    def test_refresh_clears_years_carb_dropped(self):
        self.run_command()
        self.bodies['10_SJV_SJU_1'] = self.body_without_year('10_SJV_SJU_1', 2024)
        self.run_command(refresh=True)
        record = EmissionsRecord.objects.get(facility_id=1, year=2024)
        assert record.pm25 is None and record.carb_cancer_score is None
        assert EmissionsRecord.objects.get(facility_id=1, year=2023).pm25 == Decimal('0.7')

    def test_a_failed_facility_is_marked_failed_and_its_values_kept(self):
        self.statuses['15_MD_KER_2'] = 500
        before = EmissionsRecord.objects.get(facility_id=3, year=2024).pm25
        self.run_command()
        assert Facility.objects.get(pk=3).pollution_map_report == 'failed:a24_cei_facems_geoid'
        assert EmissionsRecord.objects.get(facility_id=3, year=2024).pm25 == before
        notes = SourceImport.objects.get(source=pollution_map.SOURCE).notes
        assert notes['failed'] == 1 and notes['failed_geoids'] == ['15_MD_KER_2'] and notes['remaining'] == 1

    def test_malformed_body_on_a_resumed_crawl_is_a_failed_facility(self):
        Facility.objects.filter(pk=1).update(pollution_map_report='a24_cei_facems_geoid')
        self.bodies['15_SJV_SJU_2'] = BROKEN
        self.run_command()
        assert '15_SJV_SJU_2' in self.err.getvalue()
        assert self.facility_requests() == ['15_SJV_SJU_2', '15_MD_KER_2']
        assert Facility.objects.get(pk=2).pollution_map_report == 'failed:a24_cei_facems_geoid'
        assert Facility.objects.get(pk=3).pollution_map_report == 'a24_cei_facems_geoid'
        assert SourceImport.objects.get(source=pollution_map.SOURCE).notes['failed_geoids'] == ['15_SJV_SJU_2']

    def test_stop_signal_handlers_are_installed_for_the_run_and_restored(self):
        before = {number: signal.getsignal(number) for number in (signal.SIGTERM, signal.SIGHUP)}
        seen = {}
        original = pollution_map.discover_report

        def spy(text):
            seen.update({number: signal.getsignal(number) for number in before})
            return original(text)

        with patch.object(pollution_map, 'discover_report', side_effect=spy):
            self.run_command()
        for number, handler in seen.items():
            assert handler is not before[number]
            with pytest.raises(SystemExit):
                handler(number, None)
        assert set(seen) == set(before)
        assert {number: signal.getsignal(number) for number in before} == before

    def test_stops_after_consecutive_failures(self):
        for facility in self.add_copies(MAX_CONSECUTIVE_NO_DATA):
            self.statuses[pollution_map.geoid(facility)] = 500
        before = stats.generation()
        with pytest.raises(CommandError, match='25 facilities in a row gave no data'):
            self.run_command()
        assert stats.generation() == before + 1
        assert not SourceImport.objects.filter(source=pollution_map.SOURCE).exists()

    def test_a_page_with_no_active_report_is_a_command_error(self):
        self.index = '<html>\n// rpt=a24_cei_facems_geoid\n</html>'
        with pytest.raises(CommandError, match='--report'):
            self.run_command()
        assert self.facility_requests() == []

    def test_report_option_names_the_release_without_the_page(self):
        self.index = '<html></html>'
        self.run_command(report='a24_cei_facems_geoid', limit=10)
        assert pollution_map.MAP_URL not in self.requested_urls()
        assert 'rpt=a24_cei_facems_geoid' in self.requested_urls()[-1]

    def test_report_option_must_look_like_a_report(self):
        with pytest.raises(CommandError, match='--report'):
            self.run_command(report='nope')

    def test_the_highest_active_report_on_the_page_is_used(self):
        self.index = "<html>var a = 'rpt=a25_cei_facems_geoid'; var b = 'rpt=a24_cei_facems_geoid';</html>"
        self.run_command()
        assert 'rpt=a25_cei_facems_geoid' in [url for url in self.requested_urls() if 'geoid=' in url][-1]

    def test_the_map_page_is_retried_like_a_facility(self):
        self.map_failures = 2
        self.run_command(limit=10)
        waits = [call.args[0] for call in pollution_map.time.sleep.call_args_list]
        assert waits[:2] == [5, 15]
        assert self.requested_urls().count(pollution_map.MAP_URL) == 3

    def test_an_unreadable_map_page_is_a_command_error_not_a_pinned_report(self):
        self.map_failures = 99
        with pytest.raises(CommandError, match='--report'):
            self.run_command()
        assert self.facility_requests() == []
        assert not SourceImport.objects.filter(source=pollution_map.SOURCE).exists()

    def test_an_older_report_than_the_stored_one_is_refused(self):
        Facility.objects.filter(pk=1).update(pollution_map_report='a25_cei_facems_geoid')
        before = EmissionsRecord.objects.get(facility_id=1, year=2024).pm25
        with pytest.raises(CommandError, match='older'):
            self.run_command()  # the page names a24
        with pytest.raises(CommandError, match='older'):
            self.run_command(report='a24_cei_facems_geoid', refresh=True)
        assert self.facility_requests() == []
        assert EmissionsRecord.objects.get(facility_id=1, year=2024).pm25 == before

    def test_a_newer_report_than_the_stored_one_fetches_everything_again(self):
        self.run_command()
        self.index = "<html>var u = 'rpt=a25_cei_facems_geoid';</html>"
        self.requests.clear()
        self.run_command()
        assert sorted(self.facility_requests()) == ['10_SJV_SJU_1', '15_MD_KER_2', '15_SJV_SJU_2']

    def test_facility_option_and_pause(self):
        plant = Facility.objects.get(pk=1)
        cement = Facility.objects.get(pk=3)
        # The clock: 0.0 at the first request's start, 0.2 on every call after, so the second must wait.
        clock = iter([0.0])
        with patch.object(pollution_map.time, 'monotonic', side_effect=lambda: next(clock, 0.2)):
            self.run_command(facility=[plant.sqid, plant.sqid, cement.sqid], pause=1.0)
        assert self.facility_requests() == ['10_SJV_SJU_1', '15_MD_KER_2']
        waits = [call.args[0] for call in pollution_map.time.sleep.call_args_list]
        assert waits and all(0 < wait <= 1.0 for wait in waits)

    def test_unknown_facility_is_a_command_error(self):
        with pytest.raises(CommandError):
            self.run_command(facility=['nope'])

    def test_rank_agreement_from_stored_scores(self):
        self.run_command()
        agreement = SourceImport.objects.get(source=pollution_map.SOURCE).notes['agreement']
        assert agreement['year'] == 2024 and {'cancer', 'chronic', 'acute'} <= agreement.keys()

    def test_bumps_the_cache_generation(self):
        before = stats.generation()
        self.run_command()
        assert stats.generation() == before + 1

    def run_to_the_end(self, **options):
        cache.clear()
        self.run_command(**options)
        cache.clear()
        return SourceImport.objects.filter(source=pollution_map.SOURCE).latest('pk').notes

    def test_a_full_crawl_publishes_pm25_as_the_default(self):
        # The fixture's 2024 records already carry PM2.5, which alone must not flip the default.
        cache.clear()
        assert stats.default_criteria(2024) == 'nox'
        notes = self.run_to_the_end()
        assert notes['complete'] is True and notes['remaining'] == 0 and notes['last_year'] == 2024
        assert stats.default_criteria(2024) == 'pm25'

    def test_a_year_without_pm25_stays_on_nox_after_a_full_crawl(self):
        self.specs['10_SJV_SJU_1'] = [spec for spec in self.specs['10_SJV_SJU_1'] if spec[4] != 2023]
        for geoid in self.specs:
            self.bodies[geoid] = self.body_for(geoid)
        self.run_to_the_end()
        EmissionsRecord.objects.filter(year=2023).update(pm25=None)
        cache.clear()
        assert stats.default_criteria(2023) == 'nox' and stats.default_criteria(2024) == 'pm25'

    def test_limit_and_facility_runs_never_publish(self):
        for options in ({'limit': 1}, {'facility': [Facility.objects.get(pk=1).sqid]}):
            SourceImport.objects.all().delete()
            Facility.objects.update(pollution_map_report='')
            notes = self.run_to_the_end(**options)
            assert notes['complete'] is False
            assert stats.default_criteria(2024) == 'nox', options

    def test_a_stopped_run_never_publishes(self):
        for facility in self.add_copies(MAX_CONSECUTIVE_NO_DATA):
            self.statuses[pollution_map.geoid(facility)] = 500
        with pytest.raises(CommandError):
            self.run_command()
        cache.clear()
        assert stats.default_criteria(2024) == 'nox'

    def test_facilities_without_an_air_basin_do_not_block_a_full_crawl(self):
        plant = Facility.objects.get(pk=1)
        odd = Region.objects.create(name='Odd APCD', slug='odd-apcd', type=Region.Type.AIR_DISTRICT, external_id='ZZZ')
        Facility.objects.create(name='ODD', county_code=10, air_district=odd, facid=500, metadata_year=2024, point=plant.point)
        notes = self.run_to_the_end()
        assert notes['complete'] is True and notes['no_basin'] == 1 and notes['remaining'] == 0

    def test_limit_zero_fetches_nothing_and_negative_is_an_error(self):
        self.run_command(limit=0)
        assert self.facility_requests() == []
        assert not Facility.objects.exclude(pollution_map_report='').exists()
        with pytest.raises(CommandError, match='--limit'):
            self.run_command(limit=-1)

    def test_a_facility_with_a_validation_or_database_error_fails_alone(self):
        from django.core.exceptions import ValidationError
        from django.db import DatabaseError

        for error in (ValidationError('bad value'), DatabaseError('boom')):
            Facility.objects.update(pollution_map_report='')
            original = EmissionsRecord.objects.bulk_update
            calls = []

            def flaky(*args, **kwargs):
                calls.append(1)
                if len(calls) == 1:
                    raise error
                return original(*args, **kwargs)

            with patch.object(type(EmissionsRecord.objects), 'bulk_update', side_effect=flaky):
                self.run_command()
            notes = SourceImport.objects.filter(source=pollution_map.SOURCE).latest('pk').notes
            assert notes['failed'] == 1 and notes['fetched'] == 2, error
            assert Facility.objects.get(pk=1).pollution_map_report == 'failed:a24_cei_facems_geoid', error

    def test_the_first_facilities_failing_to_parse_do_not_condemn_the_report(self):
        self.bodies['10_SJV_SJU_1'] = BROKEN
        self.bodies['15_SJV_SJU_2'] = BROKEN
        self.run_command()
        notes = SourceImport.objects.get(source=pollution_map.SOURCE).notes
        assert notes['failed'] == 2 and len(notes['failed_geoids']) == 2 and notes['fetched'] == 1
        assert Facility.objects.get(pk=3).pollution_map_report == 'a24_cei_facems_geoid'

    def test_an_empty_response_keeps_values_the_facility_already_has(self):
        self.run_command()
        self.bodies['10_SJV_SJU_1'] = EMPTY
        cache.clear()
        self.run_command(refresh=True)
        assert EmissionsRecord.objects.get(facility_id=1, year=2024).pm25 == Decimal('0.9')
        assert EmissionsRecord.objects.get(facility_id=1, year=2024).carb_cancer_score is not None
        assert Facility.objects.get(pk=1).pollution_map_report == 'empty:a24_cei_facems_geoid'
        notes = SourceImport.objects.filter(source=pollution_map.SOURCE).latest('pk').notes
        assert notes['kept'] == 1 and notes['empty'] == 2

    def test_an_empty_response_is_marked_empty_and_done(self):
        self.run_command()
        assert Facility.objects.get(pk=2).pollution_map_report == 'empty:a24_cei_facems_geoid'
        self.requests.clear()
        self.run_command()
        assert self.facility_requests() == []

    def add_copies(self, count):
        plant = Facility.objects.get(pk=1)
        return [
            Facility.objects.create(
                name=f'COPY {facid}', county_code=10, air_district=plant.air_district, facid=facid,
                metadata_year=2024, point=plant.point,
            ) for facid in range(100, 100 + count)
        ]

    def test_stops_after_consecutive_facilities_with_no_data(self):
        # Empties and new failures, alternating, after facility 3's rows.
        copies = self.add_copies(30)
        for index, facility in enumerate(copies):
            if index % 2:
                self.statuses[pollution_map.geoid(facility)] = 404
        with pytest.raises(CommandError, match='25 facilities in a row gave no data'):
            self.run_command()
        report = 'a24_cei_facems_geoid'
        # The 25 that tripped the stop are marked failed (the stop turns the streak's empties into failures);
        # the rest are untouched.
        assert [facility.pollution_map_report for facility in Facility.objects.filter(pk__in=[c.pk for c in copies[:4]]).order_by('pk')] == [
            f'failed:{report}'] * 4
        assert not Facility.objects.filter(pk__in=[c.pk for c in copies[:25]], pollution_map_report='').exists()
        assert not Facility.objects.filter(pk__in=[c.pk for c in copies[25:]]).exclude(pollution_map_report='').exists()
        assert not SourceImport.objects.filter(source=pollution_map.SOURCE).exists()
        # The rerun starts with the unfetched facilities.
        self.requests.clear()
        self.statuses.clear()
        for facility in copies:
            self.bodies[pollution_map.geoid(facility)] = make_body([make_row(10, 'SJV', 'SJU', facility.facid, 2024, 1.0, .9)])
        self.run_command()
        assert self.facility_requests()[:5] == [pollution_map.geoid(facility) for facility in copies[25:]]

    def test_rows_reset_the_no_data_count(self):
        copies = self.add_copies(40)
        middle = copies[20]
        self.bodies[pollution_map.geoid(middle)] = make_body([make_row(10, 'SJV', 'SJU', middle.facid, 2024, 1.0, .9)])
        self.run_command()
        assert SourceImport.objects.get(source=pollution_map.SOURCE).notes['empty'] == 40

    def test_a_failed_facility_is_retried_last_on_the_next_run(self):
        report = 'a24_cei_facems_geoid'
        Facility.objects.filter(pk=1).update(pollution_map_report=f'failed:{report}')
        self.run_command()
        assert self.facility_requests() == ['15_SJV_SJU_2', '15_MD_KER_2', '10_SJV_SJU_1']
        assert Facility.objects.get(pk=1).pollution_map_report == report

    def previously_failed_copies(self, count, fresh_body):
        """`count` copies marked failed (404 or an unreadable body again), then 4 unfetched ones answering `fresh_body`."""
        report = 'a24_cei_facems_geoid'
        Facility.objects.filter(pk__in=[1, 2, 3]).update(pollution_map_report=report)
        copies = self.add_copies(count + 4)
        known, unfetched = copies[:count], copies[count:]
        Facility.objects.filter(pk__in=[facility.pk for facility in known]).update(pollution_map_report=f'failed:{report}')
        for index, facility in enumerate(known):
            if index % 2:
                self.bodies[pollution_map.geoid(facility)] = BROKEN
            else:
                self.statuses[pollution_map.geoid(facility)] = 404
        for facility in unfetched:
            self.bodies[pollution_map.geoid(facility)] = fresh_body(facility)
        return known, unfetched

    def test_facilities_that_failed_before_failing_again_do_not_stop_the_run(self):
        known, unfetched = self.previously_failed_copies(
            20, lambda facility: make_body([make_row(10, 'SJV', 'SJU', facility.facid, 2024, 1.0, .9)]),
        )
        self.run_command()
        requests = self.facility_requests()
        assert requests[:len(unfetched)] == [pollution_map.geoid(facility) for facility in unfetched]
        assert sorted(requests[len(unfetched):]) == sorted(pollution_map.geoid(facility) for facility in known)
        assert not Facility.objects.filter(pk__in=[facility.pk for facility in unfetched]).exclude(
            pollution_map_report='a24_cei_facems_geoid').exists()
        notes = SourceImport.objects.get(source=pollution_map.SOURCE).notes
        assert notes['failed'] == 20 and notes['complete'] is False

    def test_facilities_that_failed_before_do_not_add_to_a_run_of_empties(self):
        # 4 new empties then 20 known failures: 24 without data, but only the 4 count.
        self.previously_failed_copies(20, lambda facility: EMPTY)
        self.run_command()
        assert SourceImport.objects.get(source=pollution_map.SOURCE).notes['failed'] == 20

    def test_new_failures_count_even_when_others_failed_before(self):
        Facility.objects.filter(pk=2).update(pollution_map_report='failed:a24_cei_facems_geoid')
        for facility in self.add_copies(MAX_CONSECUTIVE_NO_DATA):
            self.statuses[pollution_map.geoid(facility)] = 404
        with pytest.raises(CommandError, match='gave no data'):
            self.run_command()

    def test_a_few_failed_facilities_do_not_block_a_complete_run(self):
        for status, body in ((404, None), (500, None), (200, BROKEN)):
            SourceImport.objects.all().delete()
            Facility.objects.update(pollution_map_report='')
            self.statuses = {'15_SJV_SJU_2': status}
            self.bodies['15_SJV_SJU_2'] = body or EMPTY
            notes = self.run_to_the_end()
            assert notes['failed_geoids'] == ['15_SJV_SJU_2'] and notes['remaining'] == 1, status
            assert notes['complete'] is True, status
            assert Facility.objects.get(pk=2).pollution_map_report == 'failed:a24_cei_facems_geoid'

    def test_more_than_the_allowed_failed_facilities_is_not_complete(self):
        for facility in self.add_copies(MAX_FAILED + 1):
            self.statuses[pollution_map.geoid(facility)] = 404
        notes = self.run_to_the_end()
        assert notes['failed'] == MAX_FAILED + 1 and notes['complete'] is False

    def test_the_allowed_number_of_failed_facilities_is_complete(self):
        for facility in self.add_copies(MAX_FAILED):
            self.statuses[pollution_map.geoid(facility)] = 404
        notes = self.run_to_the_end()
        assert notes['failed'] == MAX_FAILED and notes['complete'] is True
        assert stats.default_criteria(2024) == 'pm25'

    def test_failed_marks_left_by_earlier_runs_count_against_complete(self):
        report = 'a24_cei_facems_geoid'
        copies = self.add_copies(MAX_FAILED + 1)
        Facility.objects.filter(pk__in=[facility.pk for facility in copies]).update(pollution_map_report=f'failed:{report}')
        for facility in copies:
            self.statuses[pollution_map.geoid(facility)] = 404
        assert self.run_to_the_end()['complete'] is False

    def test_failed_and_empty_marks_of_a_newer_release_do_not_refuse_an_older_one(self):
        Facility.objects.filter(pk=1).update(pollution_map_report='failed:a25_cei_facems_geoid')
        Facility.objects.filter(pk=2).update(pollution_map_report='empty:a25_cei_facems_geoid')
        self.run_command(report='a24_cei_facems_geoid')
        assert self.facility_requests() != []
        assert Facility.objects.get(pk=1).pollution_map_report == 'a24_cei_facems_geoid'

    def test_a_newer_release_with_values_refuses_an_older_one_and_the_audit_still_reports_on_it(self):
        Facility.objects.filter(pk=1).update(pollution_map_report='a25_cei_facems_geoid')
        with pytest.raises(CommandError, match='older'):
            self.run_command(report='a24_cei_facems_geoid')
        assert self.facility_requests() == []
        Facility.objects.filter(pk=1).update(pollution_map_report='failed:a25_cei_facems_geoid')
        assert pollution_map.newest_report_with_values() is None
        assert pollution_map.newest_marked_report() == 'a25_cei_facems_geoid'
        step = next(step for step in audit.audit() if step.command == 'import_pollution_map')
        assert 'a25_cei_facems_geoid' in step.found

    def test_newest_stored_report_ignores_marks_that_name_no_release(self):
        Facility.objects.filter(pk=1).update(pollution_map_report='failed:zz')
        Facility.objects.filter(pk=2).update(pollution_map_report='a24_cei_facems_geoid')
        assert pollution_map.newest_report_with_values() == 'a24_cei_facems_geoid'
        assert pollution_map.newest_marked_report() == 'a24_cei_facems_geoid'

    def test_the_streak_of_empties_that_trips_the_stop_is_retried_next_run(self):
        report = 'a24_cei_facems_geoid'
        copies = self.add_copies(MAX_CONSECUTIVE_NO_DATA + 5)
        with pytest.raises(CommandError, match='gave no data'):
            self.run_command()
        # Facility 2's empty answer was followed by rows, so it keeps its mark; the 25 copies are the streak.
        streak = Facility.objects.filter(pk__in=[c.pk for c in copies[:25]])
        assert set(streak.values_list('pollution_map_report', flat=True)) == {f'failed:{report}'}
        assert Facility.objects.get(pk=2).pollution_map_report == f'empty:{report}'
        assert not Facility.objects.filter(pk__in=[c.pk for c in copies[25:]]).exclude(pollution_map_report='').exists()

    def test_empties_followed_by_rows_keep_their_empty_mark(self):
        copies = self.add_copies(5)
        last = copies[-1]
        self.bodies[pollution_map.geoid(last)] = make_body([make_row(10, 'SJV', 'SJU', last.facid, 2024, 1.0, .9)])
        self.run_command()
        assert Facility.objects.get(pk=2).pollution_map_report == 'empty:a24_cei_facems_geoid'
        assert Facility.objects.get(pk=copies[0].pk).pollution_map_report == 'empty:a24_cei_facems_geoid'

    def test_a_failure_during_refresh_keeps_a_done_facilitys_mark(self):
        report = 'a24_cei_facems_geoid'
        self.run_command()
        assert Facility.objects.get(pk=2).pollution_map_report == f'empty:{report}'
        self.statuses['10_SJV_SJU_1'] = 404
        self.statuses['15_SJV_SJU_2'] = 404
        self.run_command(refresh=True)
        assert Facility.objects.get(pk=1).pollution_map_report == report
        assert Facility.objects.get(pk=2).pollution_map_report == f'empty:{report}'
        notes = SourceImport.objects.filter(source=pollution_map.SOURCE).latest('pk').notes
        assert notes['failed'] == 2 and sorted(notes['failed_geoids']) == ['10_SJV_SJU_1', '15_SJV_SJU_2']

    def test_prior_failures_failing_again_end_the_retry_queue_without_an_error(self):
        report = 'a24_cei_facems_geoid'
        Facility.objects.filter(pk__in=[1, 2, 3]).update(pollution_map_report=report)
        copies = self.add_copies(30)
        Facility.objects.filter(pk__in=[c.pk for c in copies]).update(pollution_map_report=f'failed:{report}')
        for facility in copies:
            self.statuses[pollution_map.geoid(facility)] = 404
        self.run_command()
        assert len(self.facility_requests()) == MAX_CONSECUTIVE_NO_DATA
        notes = SourceImport.objects.get(source=pollution_map.SOURCE).notes
        assert notes['failed'] == MAX_CONSECUTIVE_NO_DATA and notes['complete'] is False
        assert '5 untried' in self.err.getvalue()
        # All 30 keep their failed mark.
        assert Facility.objects.filter(pollution_map_report=f'failed:{report}').count() == 30

    def test_prior_failed_facilities_answering_empty_are_marked_empty_and_do_not_stop_the_run(self):
        report = 'a24_cei_facems_geoid'
        copies = self.add_copies(30)
        Facility.objects.filter(pk__in=[c.pk for c in copies]).update(pollution_map_report=f'failed:{report}')
        self.run_command()
        assert Facility.objects.filter(pk__in=[c.pk for c in copies], pollution_map_report=f'empty:{report}').count() == 30
        notes = SourceImport.objects.get(source=pollution_map.SOURCE).notes
        assert notes['empty'] >= 30 and notes['failed'] == 0

    def test_error_lines_name_the_facility_once(self):
        self.statuses['15_SJV_SJU_2'] = 404
        self.run_command()
        assert self.err.getvalue().count('15_SJV_SJU_2') == 1

    def set_bulk(self, facemsall=(), oilgas=()):
        self.bulk_bodies['facemsall'] = FACEMSALL_HEADER + ''.join(
            f'"{year}","1","{year}_{geoid}","{pm}","{pm25}","1.5","0.5","0.1"\n' for geoid, year, pm, pm25 in facemsall
        )
        self.bulk_bodies['oilgas'] = OILGAS_HEADER + ''.join(
            f'"1",{year},{geoid.split("_")[0]},"{geoid.split("_")[1]}","{geoid.split("_")[2]}",{geoid.split("_")[3]},{pm},{pm25},1.5,0.5,0.1\n'
            for geoid, year, pm, pm25 in oilgas
        )

    def give_pm(self, pk=2, year=2024, pm='20'):
        EmissionsRecord.objects.filter(facility_id=pk, year=year).update(pm=Decimal(pm))

    def test_bulk_fills_an_empty_facility_and_marks_it_bulk(self):
        self.give_pm()
        self.run_command()
        self.set_bulk(facemsall=[('15_SJV_SJU_2', 2024, '20.1', '16.798')])
        out = self.run_command(bulk=True)
        record = EmissionsRecord.objects.get(facility_id=2, year=2024)
        assert record.pm25 == Decimal('16.798') and record.carb_cancer_score == 1.5
        assert Facility.objects.get(pk=2).pollution_map_report == 'bulk:' + REPORT
        assert '1 facilities checked, 1 filled from the bulk files (1 years)' in out

    def test_bulk_picks_the_candidate_matching_our_pm(self):
        self.give_pm()
        self.run_command()
        self.set_bulk(
            facemsall=[('15_SJV_SJU_2', 2024, '480', '1.0'), ('15_SJV_SJU_2', 2024, '20', '16.0')],
            oilgas=[('15_SJV_SJU_2', 2024, '0.025', '0.02')],
        )
        self.run_command(bulk=True)
        assert EmissionsRecord.objects.get(facility_id=2, year=2024).pm25 == Decimal('16.0')

    def test_bulk_skips_slices_and_keeps_empty(self):
        self.give_pm()
        self.run_command()
        self.set_bulk(oilgas=[('15_SJV_SJU_2', 2024, '0.025', '0.02')])
        out = self.run_command(bulk=True)
        assert EmissionsRecord.objects.get(facility_id=2, year=2024).pm25 is None
        assert Facility.objects.get(pk=2).pollution_map_report == 'empty:' + REPORT
        assert '1 years with no matching PM total' in out

    def test_bulk_mark_goes_back_to_empty_when_nothing_matches_and_keeps_values(self):
        self.give_pm()
        EmissionsRecord.objects.filter(facility_id=2, year=2024).update(pm25=Decimal('16.0'))
        Facility.objects.filter(pk=2).update(pollution_map_report='bulk:' + REPORT)
        self.run_command(bulk=True)
        assert Facility.objects.get(pk=2).pollution_map_report == 'empty:' + REPORT
        assert EmissionsRecord.objects.get(facility_id=2, year=2024).pm25 == Decimal('16.0')

    def test_bulk_ignores_facilities_with_rows(self):
        self.run_command()
        self.set_bulk(facemsall=[('10_SJV_SJU_1', 2024, '1.0', '5.0')])
        self.run_command(bulk=True)
        assert Facility.objects.get(pk=1).pollution_map_report == REPORT
        assert EmissionsRecord.objects.get(facility_id=1, year=2024).pm25 == Decimal('0.9')

    def test_bulk_download_failure_is_a_command_error(self):
        self.bulk_status = 404
        with pytest.raises(CommandError):
            self.run_command(bulk=True)

    def test_bulk_cannot_combine_with_limit(self):
        for option in ({'limit': 1}, {'facility': ['x']}, {'refresh': True}):
            with pytest.raises(CommandError):
                self.run_command(bulk=True, **option)

    def test_full_crawl_runs_the_bulk_step_and_stamps_it(self):
        self.give_pm()
        self.set_bulk(facemsall=[('15_SJV_SJU_2', 2024, '20', '16.0')])
        self.run_command()
        assert Facility.objects.get(pk=2).pollution_map_report == 'bulk:' + REPORT
        assert SourceImport.objects.latest('pk').notes['bulk_filled'] == 1

    def test_full_crawl_survives_a_bulk_failure(self):
        self.bulk_status = 404
        self.run_command()
        assert SourceImport.objects.latest('pk').notes['bulk_filled'] == 0
        assert 'Bulk files skipped' in self.err.getvalue()

    def test_full_crawl_survives_a_malformed_bulk_row(self):
        self.give_pm()
        self.bulk_bodies['facemsall'] = FACEMSALL_HEADER + '"2024","1"\n'
        self.run_command()
        assert SourceImport.objects.latest('pk').notes['bulk_filled'] == 0
        assert 'Bulk files skipped' in self.err.getvalue()

    def test_full_crawl_survives_a_database_error_in_the_bulk_step(self):
        with patch('camp.apps.emissions.management.commands.import_pollution_map.Command.fill_from_bulk', side_effect=DatabaseError('boom')):
            self.run_command()
        assert SourceImport.objects.latest('pk').notes['bulk_filled'] == 0
        assert 'Bulk files skipped' in self.err.getvalue()

    def test_a_stop_during_the_bulk_step_clears_the_caches(self):
        with patch('camp.apps.emissions.management.commands.import_pollution_map.Command.fill_from_bulk', side_effect=SystemExit(143)):
            with patch.object(stats, 'clear_caches') as clear:
                with pytest.raises(SystemExit):
                    self.run_command()
        assert clear.called

    def test_refetching_a_bulk_facility_that_answers_empty_keeps_its_mark_and_values(self):
        self.give_pm()
        EmissionsRecord.objects.filter(facility_id=2, year=2024).update(pm25=Decimal('16.0'))
        Facility.objects.filter(pk=2).update(pollution_map_report='bulk:' + REPORT)
        sqid = Facility.objects.get(pk=2).sqid
        self.run_command(facility=[sqid])
        assert Facility.objects.get(pk=2).pollution_map_report == 'bulk:' + REPORT
        assert EmissionsRecord.objects.get(facility_id=2, year=2024).pm25 == Decimal('16.0')

    def test_a_failure_partway_through_the_bulk_step_stamps_what_was_filled(self):
        self.give_pm()
        self.run_command()
        copy = self.add_copies(1)[0]
        record = EmissionsRecord.objects.get(facility_id=2, year=2024)
        record.pk = None
        record.facility = copy
        record.save()
        Facility.objects.filter(pk=copy.pk).update(pollution_map_report='empty:' + REPORT)
        self.set_bulk(facemsall=[
            ('15_SJV_SJU_2', 2024, '20.1', '16.798'), (pollution_map.geoid(copy), 2024, '20.1', '16.798'),
        ])
        real = EmissionsRecord.objects.bulk_update
        calls = []

        def flaky(*args, **kwargs):
            calls.append(1)
            if len(calls) > 1:
                raise DatabaseError('boom')
            return real(*args, **kwargs)

        with patch.object(EmissionsRecord.objects, 'bulk_update', side_effect=flaky):
            self.run_command()
        assert 'Bulk files skipped' in self.err.getvalue()
        assert SourceImport.objects.latest('pk').notes['bulk_filled'] == 1
        assert Facility.objects.get(pk=2).pollution_map_report == 'bulk:' + REPORT

    def test_the_no_data_stop_leaves_bulk_facilities_marked_bulk(self):
        self.run_command()
        self.add_copies(30)
        originals = list(Facility.objects.filter(pk__lte=3))
        for key in self.bodies:
            self.bodies[key] = EMPTY
        EmissionsRecord.objects.filter(facility__in=originals).update(pm25=Decimal('16.0'))
        Facility.objects.filter(pk__in=[f.pk for f in originals]).update(pollution_map_report='bulk:' + REPORT)
        with pytest.raises(CommandError, match='gave no data'):
            self.run_command(refresh=True)
        assert set(Facility.objects.filter(pk__in=[f.pk for f in originals]).values_list('pollution_map_report', flat=True)) == {'bulk:' + REPORT}

    def test_bulk_clears_the_caches_when_it_fills(self):
        self.give_pm()
        self.run_command()
        self.set_bulk(facemsall=[('15_SJV_SJU_2', 2024, '20.1', '16.798')])
        with patch.object(stats, 'clear_caches') as clear:
            self.run_command(bulk=True)
        assert clear.called

    def test_limited_crawl_does_not_run_the_bulk_step(self):
        self.run_command(limit=1)
        assert self.bulk_requests() == []
