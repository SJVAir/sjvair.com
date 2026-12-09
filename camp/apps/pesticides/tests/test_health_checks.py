from datetime import timedelta
from unittest.mock import patch

import pytest
from constance import config as constance_config
from django.test import TestCase
from django.utils import timezone

from health_check.exceptions import ServiceWarning

from camp.apps.pesticides import tasks
from camp.apps.pesticides.health_checks import SprayDaysHealthCheck


class SprayDaysHealthCheckTests(TestCase):
    def test_warns_when_never_fetched(self):
        with pytest.raises(ServiceWarning):
            SprayDaysHealthCheck().run()

    def test_passes_when_fresh(self):
        constance_config.SPRAYDAYS_LAST_FETCH_AT = timezone.now() - timedelta(hours=3)
        SprayDaysHealthCheck().run()

    def test_warns_when_stale(self):
        constance_config.SPRAYDAYS_LAST_FETCH_AT = timezone.now() - timedelta(hours=28)
        with pytest.raises(ServiceWarning):
            SprayDaysHealthCheck().run()

    def test_stamp_written_on_success(self):
        with patch('camp.apps.pesticides.spraydays.fetch_applications'):
            tasks.fetch_pesticide_notices.call_local()
        SprayDaysHealthCheck().run()

    def test_stamp_not_written_on_failure(self):
        with patch('camp.apps.pesticides.spraydays.fetch_applications', side_effect=RuntimeError('boom')):
            with pytest.raises(RuntimeError):
                tasks.fetch_pesticide_notices.call_local()
        with pytest.raises(ServiceWarning):
            SprayDaysHealthCheck().run()

    def test_labels_and_repr(self):
        check = SprayDaysHealthCheck()
        assert check.labels == {'check': 'SprayDays'}
        assert repr(check) == 'SprayDays'
