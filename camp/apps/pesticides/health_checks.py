import dataclasses
from datetime import timedelta

from constance import config as constance_config
from django.conf import settings
from django.utils import timezone
from django.utils.timesince import timesince

from health_check.base import HealthCheck
from health_check.exceptions import ServiceWarning, ServiceReturnedUnexpectedResult


@dataclasses.dataclass
class SprayDaysHealthCheck(HealthCheck):
    # fetch_pesticide_notices runs daily (14:00 UTC) and stamps
    # SPRAYDAYS_LAST_FETCH_AT on success; the newest notice's age can't be
    # used since quiet winter weeks have no new notices.
    limit: timedelta = dataclasses.field(default_factory=lambda: timedelta(hours=27), repr=False)

    def __repr__(self):
        return 'SprayDays'

    @property
    def labels(self):
        return {'check': 'SprayDays'}

    def run(self):
        try:
            last = constance_config.SPRAYDAYS_LAST_FETCH_AT

            if last is None or last == settings.EARTHDATA_TOKEN_NOT_SET:
                raise ServiceWarning('No successful fetch recorded.')

            if timezone.now() - last > self.limit:
                raise ServiceWarning(f'Last successful fetch was {timesince(last)} ago.')
        except ServiceWarning:
            raise
        except Exception as e:
            raise ServiceReturnedUnexpectedResult(e.__class__.__name__) from e
