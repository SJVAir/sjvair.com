import dataclasses
from datetime import timedelta

from django.utils import timezone
from django.utils.timesince import timesince

from health_check.base import HealthCheck
from health_check.exceptions import ServiceWarning, ServiceReturnedUnexpectedResult

from camp.apps.emissions.models import SourceImport


@dataclasses.dataclass
class SourceImportHealthCheck(HealthCheck):
    """Warns when a source's newest SourceImport row is older than `limit`."""

    source: str = dataclasses.field(default='', repr=False)
    name: str = dataclasses.field(default='', repr=False)
    limit: timedelta = dataclasses.field(default=timedelta(days=8), repr=False)

    def __repr__(self):
        return self.name

    @property
    def labels(self):
        return {'check': self.name}

    def run(self):
        try:
            latest = SourceImport.latest(self.source)

            if latest is None:
                raise ServiceWarning('No imports recorded.')

            if timezone.now() - latest.imported_at > self.limit:
                raise ServiceWarning(f'Last import was {timesince(latest.imported_at)} ago.')
        except ServiceWarning:
            raise
        except Exception as e:
            raise ServiceReturnedUnexpectedResult(e.__class__.__name__) from e


@dataclasses.dataclass(repr=False)
class WellSTARHealthCheck(SourceImportHealthCheck):
    # import_wells runs weekly (Sundays 12:00 UTC).
    source: str = dataclasses.field(default='wellstar', repr=False)
    name: str = dataclasses.field(default='CalGEM WellSTAR', repr=False)
    limit: timedelta = dataclasses.field(default=timedelta(days=8), repr=False)


@dataclasses.dataclass(repr=False)
class ICISAirHealthCheck(SourceImportHealthCheck):
    # Imported weekly (Mondays).
    source: str = dataclasses.field(default='icis-air', repr=False)
    name: str = dataclasses.field(default='EPA ICIS-Air', repr=False)
    limit: timedelta = dataclasses.field(default=timedelta(days=8), repr=False)


@dataclasses.dataclass(repr=False)
class CarbonMapperHealthCheck(SourceImportHealthCheck):
    # Imported monthly (the 4th).
    source: str = dataclasses.field(default='carbon-mapper', repr=False)
    name: str = dataclasses.field(default='Carbon Mapper', repr=False)
    limit: timedelta = dataclasses.field(default=timedelta(days=33), repr=False)
