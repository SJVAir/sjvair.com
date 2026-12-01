import logging
import re
import time

import requests

from django.conf import settings

logger = logging.getLogger(__name__)

TIMEOUT = (10, 120)  # (connect, read) seconds
BACKOFF = (10, 30, 90, 270)  # seconds waited before each retry
RETRIED_ERRORS = (requests.ConnectionError, requests.Timeout, requests.exceptions.ChunkedEncodingError)


class CIMISError(Exception):
    """A CIMIS request failed for good. Never carries the API key."""


def _to_data_item_code(name):
    """
    CIMIS's hourly-data response keys each field by PascalCase (e.g.
    'HlyAirTmp'), and CIMIS.ENTRY_MAP uses that same casing so response
    parsing and field lookup share one name. But the live
    GetDataByStationNumber endpoint's `dataItems` query param rejects
    PascalCase -- confirmed live 2026-07-31: 'HlyAirTmp' -> 404
    ERR1035-DATA ITEM NOT FOUND, 'hly-air-tmp' -> 200 with data. Converts
    on the way out so callers can keep using the PascalCase names.
    """
    return re.sub(r'(?<!^)(?=[A-Z])', '-', name).lower()


class CIMISAPI:
    base_url = 'https://et.water.ca.gov'

    def __init__(self, app_key=None, retries=0, sleep=time.sleep):
        self.app_key = app_key or settings.CIMIS_API_KEY
        self.retries = retries
        self.sleep = sleep
        self.session = requests.Session()
        self.session.headers.update({
            'Ocp-Apim-Subscription-Key': self.app_key,
        })

    @staticmethod
    def _error_text(response):
        try:
            body = response.json()
            if isinstance(body, dict):
                text = body.get('error') or body.get('Message')
                if text:
                    return str(text)
        except ValueError:
            pass
        return str(response.text)[:500]

    def _get(self, path, params=None):
        url = f'{self.base_url}{path}'
        attempt = 0
        while True:
            error = None
            try:
                response = self.session.get(url, params=params, timeout=TIMEOUT)
            except RETRIED_ERRORS as err:
                # ChunkedEncodingError: the body was cut off mid-read.
                error = err
                reason = type(err).__name__
                failure = f'{path}: {reason}'
            else:
                status = response.status_code
                if status < 400:
                    try:
                        return response.json()
                    except ValueError as err:
                        # A 2xx whose body isn't JSON (e.g. a gateway's HTML page).
                        error = err
                        reason = 'answer is not JSON'
                        failure = f'{path}: HTTP {status}: answer is not JSON ({err})'
                else:
                    reason = f'HTTP {status}'
                    failure = f'{path}: HTTP {status}: {self._error_text(response)}'
                    if status != 429 and status < 500:
                        raise CIMISError(failure)

            if attempt >= self.retries:
                raise CIMISError(failure) from error
            wait = BACKOFF[min(attempt, len(BACKOFF) - 1)]
            attempt += 1
            logger.warning(
                'CIMIS %s failed (%s); retry %d of %d in %ds',
                path, reason, attempt, self.retries, wait,
            )
            self.sleep(wait)

    def get_stations(self):
        return self._get('/StationWeb/GetAllStations')['Stations']

    def get_hourly_data(self, station_numbers, start_date, end_date, data_items):
        params = {
            'stationNbrs': ','.join(str(n) for n in station_numbers),
            'startDate': start_date.strftime('%Y-%m-%d'),
            'endDate': end_date.strftime('%Y-%m-%d'),
            'dataItems': ','.join(_to_data_item_code(item) for item in data_items),
            'unitOfMeasure': 'E',
            'isHourly': 'true',
        }
        return self._get('/StationWeb/GetDataByStationNumber', params=params)['Data']['Providers']
