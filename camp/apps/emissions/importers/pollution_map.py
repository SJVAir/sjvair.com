"""
Facility PM2.5 and CARB's toxicity scores from the Pollution Mapping Tool.

The tool's map loads each facility's popup from one JSON endpoint
(`json03.php?geoid='{CO}_{AB}_{DIS}_{FACID}'&rpt=...&json=y`). One call per
facility returns every inventory year from 2008 on. PM2.5 there is CARB's
estimate from the facility's total PM (particle-size profiles per source type),
not a facility-reported value. A `year=` request returns nothing.

The endpoint answers header-only for some facilities the map does show, which it serves from two bulk files
(`aNN_facemsall<date>.txt` for GHG reporters, `aNN_facemsone_oilgastable.txt` for oil and gas). `fetch_bulk`
reads those (two requests per run); the import command trusts a bulk row only where its PM total matches ours.

Etiquette: one request a second at most, only facilities we already hold, and
once a year when CARB publishes. The report prefix (`a24_cei_facems_geoid`)
changes with each release, so `find_report` reads the current one off the map
page (the import command's `--report` names it when the page can't be read).

The body isn't strict JSON; `parse_response` tolerates leading-dot numbers
(`.716`), PHP-escaped apostrophes (`\'`) and raw control characters in strings,
and refuses NaN and Infinity.
"""

import csv
import io
import json
import math
import re
import time
from decimal import Decimal

import requests

from camp.apps.emissions.importers import ceidars

MAP_URL = 'https://www.arb.ca.gov/carbapps/pollution-map/'
ENDPOINT = 'https://www.arb.ca.gov/app/json/json03.php'
HEADERS = {
    'User-Agent': 'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36',
}
SOURCE = 'pollution-map'
REQUIRED_COLUMNS = {
    'YEAR', 'CO', 'DIS', 'FACID', 'PMT', 'PM2_5T', 'CANC_SCORE', 'CHRON_SCORE', 'ACUTE_SCORE',
}
BACKOFF = (5, 15, 45, 135)
MAX_RETRY_AFTER = 600

REPORT_RE = re.compile(r'rpt=(a\d{2}_cei_facems_geoid)')
REPORT_NAME_RE = re.compile(r'a\d{2}_cei_facems_geoid')
# A string literal (left alone) or a number with a leading dot (`.716`, `-.5`).
LEADING_DOT_RE = re.compile(r'"(?:[^"\\]|\\.)*"|(?<![\w.])(-?)\.(\d)')

# PHP escapes apostrophes inside strings (`"Reno\'S Mart"`), which JSON forbids.
# Backslashes before it come in pairs (an escaped backslash is two); a pair is
# kept and does not escape the apostrophe.
ESCAPED_QUOTE_RE = re.compile(r"(?<!\\)((?:\\\\)*)\\'")


class ReportError(Exception):
    """The body isn't a report with the columns we need."""


class FetchError(Exception):
    """CARB wouldn't answer: retries ran out, or a non-retryable status."""


def _active_html(html):
    """The page without HTML comments, block comments and `//` lines."""
    html = re.sub(r'<!--.*?-->', '', html, flags=re.S)
    html = re.sub(r'/\*.*?\*/', '', html, flags=re.S)
    return '\n'.join(line for line in html.splitlines() if not line.strip().startswith('//'))


def discover_report(html):
    """The highest active `rpt=aNN_cei_facems_geoid` on the map page, or None."""
    found = REPORT_RE.findall(_active_html(html))
    return max(found) if found else None


def discover_bulk_files(html, report):
    """(facemsall URL, oil/gas URL) for `report`'s release on the map page; None for one it doesn't name."""
    html = _active_html(html)
    prefix = re.escape(report.split('_')[0])
    facemsall = re.findall(rf'data/({prefix}_facemsall\d{{4}}_\d{{2}}_\d{{2}}[a-z]?\.txt)', html)
    oilgas = re.findall(rf'data/({prefix}_facemsone_oilgastable\.txt)', html)
    return (
        MAP_URL + 'data/' + max(facemsall) if facemsall else None,
        MAP_URL + 'data/' + oilgas[0] if oilgas else None,
    )


def geoid(facility):
    district = facility.air_district.external_id
    basin = ceidars.AIR_BASINS.get(district)
    if basin is None:
        return None
    return f'{facility.county_code}_{basin}_{district}_{facility.facid}'


def facility_url(geoid, report):
    return f'{ENDPOINT}?geoid=%27{geoid}%27&rpt={report}&json=y'


def _fix_leading_dots(match):
    if match.group(2) is None:
        return match.group(0)
    return f'{match.group(1)}0.{match.group(2)}'


def _refuse_constant(name):
    raise ValueError(f'{name} is not a number')


def parse_response(text):
    """One dict per data row, keyed by the header; numbers are Decimal, null is None."""
    body = text.strip()
    if body.startswith('('):
        body = body[1:]
    body = body.rstrip()
    if body.endswith(';'):
        body = body[:-1].rstrip()
    if body.endswith(')'):
        body = body[:-1]
    body = ESCAPED_QUOTE_RE.sub(r"\1'", body)
    body = LEADING_DOT_RE.sub(_fix_leading_dots, body)
    try:
        table = json.loads(body, parse_float=Decimal, parse_constant=_refuse_constant, strict=False)
    except ValueError as error:
        raise ReportError(f'unparseable response: {error}') from error
    if not isinstance(table, list) or not table or not isinstance(table[0], list):
        raise ReportError('response is not a table')
    header = table[0]
    if not REQUIRED_COLUMNS.issubset(header):
        raise ReportError(f'missing columns: {sorted(REQUIRED_COLUMNS - set(header))}')
    for row in table[1:]:
        if not isinstance(row, list) or len(row) != len(header):
            raise ReportError('a data row does not match the header')
    return [dict(zip(header, row)) for row in table[1:]]


def _retry_after(response):
    try:
        return min(int(response.headers.get('Retry-After')), MAX_RETRY_AFTER)
    except (AttributeError, TypeError, ValueError):
        return 0


def _get(url, label):
    """GET `url`, retrying 429, 5xx and connection errors with BACKOFF; the 200 response, else FetchError."""
    for attempt in range(len(BACKOFF) + 1):
        try:
            response = requests.get(url, headers=HEADERS, timeout=60)
        except requests.RequestException as error:
            failure = str(error)
            retry_after = 0
        else:
            if response.status_code == 200:
                return response
            failure = f'HTTP {response.status_code}'
            if response.status_code != 429 and response.status_code < 500:
                raise FetchError(f'{label}: {failure}')
            retry_after = _retry_after(response)
        if attempt == len(BACKOFF):
            raise FetchError(f'{label}: gave up after {attempt + 1} tries ({failure})')
        time.sleep(max(BACKOFF[attempt], retry_after))


def fetch_facility(geoid, report):
    """Every year CARB holds for one facility. Retries 429, 5xx and connection errors."""
    return parse_response(_get(facility_url(geoid, report), geoid).text)


def find_report():
    """The current release named on the map page (FetchError when it can't be read, None when it names no active one)."""
    return discover_report(_get(MAP_URL, 'map page').text)


BULK_KINDS = {
    'facemsall': {'required': {'YEAR', 'GEOID', 'PM', 'PM2_5', 'CANC_SCORE', 'CHRON_SCORE', 'ACUTE_SCORE'}},
    'oilgas': {'required': {'YEAR', 'CO', 'AB', 'DIS', 'FACID', 'PMT', 'PM2_5T', 'CANC_SCORE', 'CHRON_SCORE', 'ACUTE_SCORE'}},
}
BULK_NUMBERS = ('PMT', 'PM2_5T', 'CANC_SCORE', 'CHRON_SCORE', 'ACUTE_SCORE')


def _bulk_number(value, column):
    value = (value or '').strip()
    if value == '':
        return None
    try:
        number = Decimal(value)
    except ArithmeticError as error:
        raise ReportError(f'{column} is not a number: {value!r}') from error
    if not number.is_finite():
        raise ReportError(f'{column} is not a number: {value!r}')
    return number


def parse_bulk(text, kind):
    """
    One dict per usable row of a bulk file, in the crawl's keys: GEOID (no year), YEAR, PMT, PM2_5T and the
    three scores (Decimal, or None when blank). `kind` is `facemsall` or `oilgas`.
    """
    reader = csv.DictReader(io.StringIO(text.lstrip('\ufeff')))
    required = BULK_KINDS[kind]['required']
    missing = required - set(reader.fieldnames or [])
    if missing:
        raise ReportError(f'{kind}: missing columns: {sorted(missing)}')
    rows = []
    for raw in reader:
        if any(raw.get(column) is None for column in required):
            raise ReportError(f'{kind}: a row is shorter than the header')
        try:
            year = int(raw['YEAR'])
        except (TypeError, ValueError) as error:
            raise ReportError(f'{kind}: bad YEAR {raw["YEAR"]!r}') from error
        if kind == 'facemsall':
            key = raw['GEOID'].strip()
            if key.endswith('_'):
                continue
            key = key.split('_', 1)[1] if '_' in key else key
            values = {'PMT': raw['PM'], 'PM2_5T': raw['PM2_5']}
        else:
            key = f'{raw["CO"]}_{raw["AB"]}_{raw["DIS"]}_{raw["FACID"]}'
            values = {'PMT': raw['PMT'], 'PM2_5T': raw['PM2_5T']}
        for column in ('CANC_SCORE', 'CHRON_SCORE', 'ACUTE_SCORE'):
            values[column] = raw[column]
        row = {'GEOID': key, 'YEAR': year}
        for column in BULK_NUMBERS:
            row[column] = _bulk_number(values[column], column)
        rows.append(row)
    return rows


def _decode(content):
    try:
        return content.decode('utf-8')
    except UnicodeDecodeError:
        return content.decode('cp1252', errors='replace')


def fetch_bulk(report):
    """{(GEOID, YEAR): [rows]} from the release's two bulk files: facemsall rows first, then oil/gas, file order kept."""
    urls = discover_bulk_files(_get(MAP_URL, 'map page').text, report)
    index = {}
    for kind, url in zip(('facemsall', 'oilgas'), urls):
        if url is None:
            raise FetchError(f'bulk file not on the map page: {kind}')
        for row in parse_bulk(_decode(_get(url, f'bulk {kind}').content), kind):
            index.setdefault((row['GEOID'], row['YEAR']), []).append(row)
    return index


# A facility's `pollution_map_report` mark for a release R: `R` once CARB's rows are written, `empty:R` when
# CARB answered with a header only (values kept), `bulk:R` when an empty answer was filled from the bulk files,
# `failed:R` when it couldn't be fetched, read or written. `R`, `empty:R` and `bulk:R` are done; `failed:R` is
# retried by the next run.
def empty_mark(report):
    return f'empty:{report}'


def failed_mark(report):
    return f'failed:{report}'


def bulk_mark(report):
    return f'bulk:{report}'


def done_marks(report):
    return [report, empty_mark(report), bulk_mark(report)]


def mark_report(mark):
    """The release a facility mark names (`R`, `empty:R`, `bulk:R` or `failed:R`), or None when it names none."""
    report = mark.split(':', 1)[-1]
    return report if REPORT_NAME_RE.fullmatch(report) else None


def newest_report_with_values():
    """The newest release with a facility holding its rows (a plain `R` mark), or None. Failed and empty marks don't count."""
    from camp.apps.emissions.models import Facility

    marks = Facility.objects.exclude(pollution_map_report='').values_list('pollution_map_report', flat=True).distinct()
    return max((mark for mark in marks if REPORT_NAME_RE.fullmatch(mark)), default=None)


def newest_marked_report():
    """The newest release named by any facility mark (rows, empty or failed), or None."""
    from camp.apps.emissions.models import Facility

    marks = Facility.objects.exclude(pollution_map_report='').values_list('pollution_map_report', flat=True).distinct()
    return max(filter(None, map(mark_report, marks)), default=None)


def fetchable(queryset):
    """The facilities whose air district has a basin code, so a geoid: the ones the crawl can fetch."""
    return queryset.filter(air_district__external_id__in=ceidars.AIR_BASINS)


def _average_ranks(values):
    order = sorted(range(len(values)), key=lambda i: values[i])
    ranks = [0.0] * len(values)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and values[order[j + 1]] == values[order[i]]:
            j += 1
        for k in range(i, j + 1):
            ranks[order[k]] = (i + j) / 2 + 1
        i = j + 1
    return ranks


def rank_agreement(carb, ours):
    """(Spearman rho, n) over keys in both with both values > 0; rho None if n < 3 or no spread."""
    keys = [
        key for key, value in carb.items()
        if value is not None and ours.get(key) is not None and value > 0 and ours[key] > 0
    ]
    n = len(keys)
    if n < 3:
        return None, n
    a = _average_ranks([carb[key] for key in keys])
    b = _average_ranks([ours[key] for key in keys])
    mean_a, mean_b = sum(a) / n, sum(b) / n
    var_a = sum((x - mean_a) ** 2 for x in a)
    var_b = sum((y - mean_b) ** 2 for y in b)
    if var_a == 0 or var_b == 0:
        return None, n
    covariance = sum((x - mean_a) * (y - mean_b) for x, y in zip(a, b))
    return covariance / math.sqrt(var_a * var_b), n


# Each score's weight column on ToxicPollutant.
SCORE_WEIGHTS = {'cancer': 'cancer_weight', 'chronic': 'chronic_weight', 'acute': 'acute_weight'}


def year_agreement(year):
    """
    {'cancer'|'chronic'|'acute': (Spearman rho or None, n)} for one year: CARB's
    stored score per facility against our own weighted toxic pounds
    (Sum of lbs x weight over the facility's toxics), through `rank_agreement`.
    """
    from django.db.models import Sum

    from camp.apps.emissions import stats
    from camp.apps.emissions.models import EmissionsRecord, ToxicEmission, ToxicPollutant

    result = {}
    for name, weight_field in SCORE_WEIGHTS.items():
        carb = dict(
            EmissionsRecord.objects.filter(year=year, **{f'carb_{name}_score__isnull': False})
            .values_list('facility_id', f'carb_{name}_score')
        )
        ours = dict(
            ToxicEmission.objects.filter(year=year, pollutant__kind=ToxicPollutant.Kind.TOXIC)
            .values('facility_id').annotate(total=Sum(stats.weighted_lbs(weight_field)))
            .values_list('facility_id', 'total')
        )
        result[name] = rank_agreement(carb, ours)
    return result
