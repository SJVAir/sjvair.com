from datetime import timedelta

import pytest
from django.test import TestCase
from django.utils import timezone

from health_check.exceptions import ServiceWarning

from camp.apps.tempo.health_checks import TempoHealthCheck
from camp.apps.tempo.tests.test_queries import create_granule


class TempoHealthCheckTests(TestCase):
    def test_warns_when_no_granules(self):
        with pytest.raises(ServiceWarning):
            TempoHealthCheck().run()

    def test_passes_when_recent(self):
        create_granule(timestamp=timezone.now() - timedelta(hours=5))
        TempoHealthCheck().run()

    def test_warns_when_stale(self):
        create_granule(timestamp=timezone.now() - timedelta(hours=28))
        with pytest.raises(ServiceWarning):
            TempoHealthCheck().run()

    def test_newest_granule_wins(self):
        create_granule(timestamp=timezone.now() - timedelta(days=3))
        create_granule(timestamp=timezone.now() - timedelta(hours=6), product='o3tot')
        TempoHealthCheck().run()

    def test_labels_and_repr(self):
        check = TempoHealthCheck()
        assert check.labels == {'check': 'NASA TEMPO'}
        assert repr(check) == 'NASA TEMPO'
