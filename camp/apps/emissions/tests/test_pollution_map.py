from decimal import Decimal
from unittest.mock import MagicMock, patch

from django.test import TestCase

import pytest

from camp.apps.emissions.importers import pollution_map
from camp.apps.emissions.models import Facility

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
        assert pollution_map.rank_agreement({1: 1, 2: 1, 3: 1}, {1: 1, 2: 2, 3: 3})[0] is None
