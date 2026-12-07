"""
Load shedding for the data explorers (/tools/).

The explorers take a year, county, pollutant and a handful of flags in the
query string, so their pages are close to unlimited, and a crawler spread over
hundreds of IPs (one or two requests each, so no per-IP limit can see it) can
send them faster than the web dynos render them. Every request then waits in
the router's queue behind them, the API included.

Heroku's router stamps each request with the time it arrived
(X-Request-Start). An explorer page that has already waited longer than
EXPLORER_SHED_QUEUE_SECONDS gets a quick 503 instead of a render, which drains
the queue for everything else. Arrivals from our own pages (a Referer on
settings.DOMAIN, e.g. someone clicking through the explorer) get the much
longer EXPLORER_SHED_QUEUE_SECONDS_INTERNAL. Nothing is turned away unless the
site is backed up, and without the header (local dev, tests) never.
"""
import logging
import time

from typing import Optional
from urllib.parse import urlparse

from django.conf import settings
from django.http import HttpResponse

logger = logging.getLogger(__name__)

PREFIX = '/tools/'
RETRY_AFTER_SECONDS = 30


def queue_seconds(request, now=None) -> Optional[float]:
    """
    How long the request waited between the router and this dyno, or None
    without a usable X-Request-Start. Heroku sends milliseconds since the
    epoch; the `t=` prefix and microseconds or seconds (other proxies) are
    read too.
    """
    raw = request.META.get('HTTP_X_REQUEST_START', '').strip()
    if raw.startswith('t='):
        raw = raw[2:]
    try:
        stamp = float(raw)
    except ValueError:
        return None
    if stamp > 1e14:
        stamp /= 1e6
    elif stamp > 1e11:
        stamp /= 1e3
    now = time.time() if now is None else now
    return max(now - stamp, 0.0)


def _host(value):
    host = (urlparse(value).hostname or '').lower()
    return host[4:] if host.startswith('www.') else host


def is_internal(request) -> bool:
    """The Referer is one of our own pages (settings.DOMAIN or a subdomain of it)."""
    domain = _host(settings.DOMAIN or '')
    referer = _host(request.META.get('HTTP_REFERER', ''))
    return bool(domain and referer) and (referer == domain or referer.endswith(f'.{domain}'))


def should_shed(request, now=None) -> bool:
    if request.method not in ('GET', 'HEAD') or not request.path.startswith(PREFIX):
        return False
    waited = queue_seconds(request, now)
    if waited is None:
        return False
    internal = is_internal(request)
    limit = settings.EXPLORER_SHED_QUEUE_SECONDS_INTERNAL if internal else settings.EXPLORER_SHED_QUEUE_SECONDS
    if not limit or waited <= limit:
        return False
    logger.info('Shed %s after %.1fs in queue (internal=%s)', request.path, waited, internal)
    return True


SHED_PAGE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="robots" content="noindex">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>SJVAir is busy</title>
</head>
<body style="font-family:sans-serif;padding:2rem">
<p>SJVAir is busy right now. Please try again in a minute.</p>
</body>
</html>
"""


def shed_response():
    response = HttpResponse(SHED_PAGE, status=503)
    response['Retry-After'] = str(RETRY_AFTER_SECONDS)
    response['Cache-Control'] = 'no-store'
    response['X-Robots-Tag'] = 'noindex'
    return response
