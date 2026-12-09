import dataclasses
from datetime import timedelta

from django.db.models import Max
from django.utils import timezone
from django.utils.timesince import timesince

from health_check.base import HealthCheck
from health_check.exceptions import ServiceWarning, ServiceReturnedUnexpectedResult

from camp.apps.tempo.models import Granule


@dataclasses.dataclass
class TempoHealthCheck(HealthCheck):
    # Granule has no created/fetched column, so this reads the newest
    # observation hour. TEMPO only observes in daylight and NRT lags ~3 hours,
    # so the worst-case gap between new granules is about 24 hours.
    limit: timedelta = dataclasses.field(default_factory=lambda: timedelta(hours=27), repr=False)

    def __repr__(self):
        return 'NASA TEMPO'

    @property
    def labels(self):
        return {'check': 'NASA TEMPO'}

    def run(self):
        try:
            newest = Granule.objects.aggregate(newest=Max('timestamp'))['newest']

            if newest is None:
                raise ServiceWarning('No granules in database.')

            if timezone.now() - newest > self.limit:
                raise ServiceWarning(f'Newest granule is {timesince(newest)} old.')
        except ServiceWarning:
            raise
        except Exception as e:
            raise ServiceReturnedUnexpectedResult(e.__class__.__name__) from e
