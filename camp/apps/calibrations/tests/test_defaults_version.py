from django.core.cache import cache
from django.test import TestCase

from camp.apps.calibrations.models import DefaultCalibration
from camp.apps.calibrations.signals import (
    DEFAULTS_VERSION_KEY,
    bump_defaults_version,
    defaults_version,
)
from camp.apps.calibrations.utils import get_default_calibration, resolve_default_calibration
from camp.apps.entries.models import PM25
from camp.apps.monitors.purpleair.models import PurpleAir


class DefaultsVersionTests(TestCase):
    def test_bump_changes_version(self):
        version = defaults_version()
        bump_defaults_version()
        assert defaults_version() != version

    def test_missing_version_starts_new(self):
        cache.delete(DEFAULTS_VERSION_KEY)
        version = defaults_version()
        assert version
        assert defaults_version() == version

    def test_save_and_delete_bump_on_commit(self):
        # The bump waits for the commit: a request between the bump and the
        # commit would otherwise cache the old rows under the new version.
        version = defaults_version()
        with self.captureOnCommitCallbacks(execute=False) as callbacks:
            row = DefaultCalibration.objects.create(
                monitor_type='purpleair', entry_type='pm25', calibration='')
        assert defaults_version() == version
        for callback in callbacks:
            callback()
        assert defaults_version() != version

        version = defaults_version()
        with self.captureOnCommitCallbacks(execute=True):
            row.calibration = 'PM25_EPA_Oct2021'
            row.save()
        assert defaults_version() != version

        version = defaults_version()
        with self.captureOnCommitCallbacks(execute=True):
            row.delete()
        assert defaults_version() != version


class ResolveDefaultCalibrationTests(TestCase):
    def test_blank_row_falls_back(self):
        DefaultCalibration.objects.create(
            monitor_type='purpleair', entry_type='pm25', calibration='')
        stage = PurpleAir.get_default_stage(PM25)
        first = PurpleAir.ENTRY_CONFIG[PM25]['processors'][stage][0].name

        assert get_default_calibration(PurpleAir, PM25) == first
        assert resolve_default_calibration(PurpleAir, PM25, '') == first
        assert resolve_default_calibration(PurpleAir, PM25, None) == first

    def test_stored_value_wins(self):
        assert resolve_default_calibration(PurpleAir, PM25, 'PM25_EPA_Oct2021') == 'PM25_EPA_Oct2021'
