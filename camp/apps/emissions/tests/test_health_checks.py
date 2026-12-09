from datetime import timedelta

import pytest
from django.test import TestCase
from django.utils import timezone

from health_check.exceptions import ServiceWarning

from camp.apps.emissions.health_checks import (
    CarbonMapperHealthCheck,
    ICISAirHealthCheck,
    WellSTARHealthCheck,
)
from camp.apps.emissions.models import SourceImport


def make_import(source, age):
    record = SourceImport.objects.create(source=source)
    SourceImport.objects.filter(pk=record.pk).update(imported_at=timezone.now() - age)
    return record


class SourceImportHealthCheckTests(TestCase):
    def test_warns_when_no_imports(self):
        with pytest.raises(ServiceWarning, match='No imports recorded'):
            WellSTARHealthCheck().run()

    def test_passes_when_fresh(self):
        make_import('wellstar', timedelta(days=2))
        WellSTARHealthCheck().run()

    def test_warns_when_stale(self):
        make_import('wellstar', timedelta(days=9))
        with pytest.raises(ServiceWarning, match='Last import was'):
            WellSTARHealthCheck().run()

    def test_other_source_does_not_count(self):
        make_import('icis-air', timedelta(hours=1))
        with pytest.raises(ServiceWarning):
            WellSTARHealthCheck().run()

    def test_newest_import_wins(self):
        make_import('icis-air', timedelta(days=30))
        make_import('icis-air', timedelta(days=1))
        ICISAirHealthCheck().run()

    def test_carbon_mapper_allows_monthly_cadence(self):
        make_import('carbon-mapper', timedelta(days=30))
        CarbonMapperHealthCheck().run()

        SourceImport.objects.all().update(imported_at=timezone.now() - timedelta(days=34))
        with pytest.raises(ServiceWarning):
            CarbonMapperHealthCheck().run()

    def test_labels_and_repr(self):
        for cls, name in [
            (WellSTARHealthCheck, 'CalGEM WellSTAR'),
            (ICISAirHealthCheck, 'EPA ICIS-Air'),
            (CarbonMapperHealthCheck, 'Carbon Mapper'),
        ]:
            check = cls()
            assert check.labels == {'check': name}
            assert repr(check) == name
