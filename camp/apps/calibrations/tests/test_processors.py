from datetime import timedelta
from decimal import Decimal
from unittest.mock import MagicMock, patch

from django.db import models
from django.test import TestCase
from django.utils import timezone

from camp.apps.calibrations import processors
from camp.apps.calibrations.core.processors.base import BaseProcessor
from camp.apps.calibrations.utils import calibration_model_upload_to
from camp.apps.entries import models as entry_models
from camp.apps.monitors.airnow.models import AirNow
from camp.apps.monitors.bam.models import BAM1022, BAMStatus
from camp.apps.monitors.purpleair.models import PurpleAir


class CalibrationUploadPathTests(TestCase):
    def test_upload_path_uses_trainer(self):
        instance = MagicMock()
        instance.entry_type = 'pm25'
        instance.trainer = 'PM25_UnivariateLinearRegression'
        path = calibration_model_upload_to(instance, 'model.bin')
        assert 'PM25_UnivariateLinearRegression' in path
        assert 'pm25' in path
        assert path.endswith('model.bin')

    def test_upload_path_falls_back_when_trainer_empty(self):
        instance = MagicMock()
        instance.entry_type = 'pm25'
        instance.trainer = ''
        path = calibration_model_upload_to(instance, 'model.bin')
        assert 'model' in path


class ProcessorTests(TestCase):
    fixtures = ['purple-air.yaml']

    def setUp(self):
        self.monitor = PurpleAir.objects.get(sensor_id=8892)

    def test_processor_equality_and_string_repr(self):
        proc_class = processors.PM25_UnivariateLinearRegression
        proc_name = 'PM25_UnivariateLinearRegression'

        assert str(proc_class) == proc_name == proc_class.name
        assert proc_class == proc_name
        assert proc_class == proc_class
        assert proc_class != 'SomeOtherProcessor'

    def test_processor_filtering_by_class(self):
        now = timezone.now()
        pm25_entry = entry_models.PM25.objects.create(
            monitor=self.monitor,
            timestamp=now,
            value=Decimal('12.5'),
            stage=entry_models.PM25.Stage.CALIBRATED,
            processor=processors.PM25_UnivariateLinearRegression
        )

        pm25_entry.refresh_from_db()
        assert pm25_entry.processor == processors.PM25_UnivariateLinearRegression
        assert pm25_entry.processor == processors.PM25_UnivariateLinearRegression.name

        result = entry_models.PM25.objects.filter(
            stage=entry_models.PM25.Stage.CALIBRATED,
            processor=processors.PM25_UnivariateLinearRegression
        )
        assert pm25_entry in result

        empty = entry_models.PM25.objects.filter(
            processor=processors.PM25_EPA_Oct2021
        )
        assert empty.exists() == False

    def test_processor_filter_via_entry_config_alerts(self):
        now = timezone.now()

        # Create a calibrated entry using the expected processor
        entry = entry_models.PM25.objects.create(
            monitor=self.monitor,
            timestamp=now,
            value=Decimal('35.2'),
            stage=self.monitor.ENTRY_CONFIG[entry_models.PM25]['alerts']['stage'],
            processor=self.monitor.ENTRY_CONFIG[entry_models.PM25]['alerts']['processor']
        )

        # Now use the alert config to filter for that entry
        qs = entry_models.PM25.objects.filter(**self.monitor.ENTRY_CONFIG[entry_models.PM25]['alerts'])
        assert entry in qs

    def test_pm25_lcs_cleaning(self):
        base_time = timezone.now() - timedelta(hours=1)

        # Create a spike-y raw time series
        timestamps = [base_time + timedelta(minutes=i) for i in range(6)]
        values = [10, 10, 12, 13, 90, 11, 12, 10]  # The '90' is the spike to be smoothed

        raw_entries = []
        for ts, val in zip(timestamps, values):
            entry = entry_models.PM25.objects.create(
                monitor=self.monitor,
                timestamp=ts,
                sensor='a',
                value=Decimal(val),
                position=self.monitor.position,
                location=self.monitor.location,
                stage=entry_models.PM25.Stage.CORRECTED
            )
            entry.refresh_from_db()
            raw_entries.append(entry)

        # Run the cleaner on the spiked entry
        spike_idx = values.index(max(values))
        spike = raw_entries[spike_idx]
        cleaner = processors.PM25_LCS_Cleaning(spike)
        cleaned = cleaner.run()

        assert cleaned is not None, 'Cleaner returned no output'
        assert cleaned.stage == entry_models.PM25.Stage.CLEANED
        assert cleaned.value == max([
            raw_entries[spike_idx - 1].value,
            raw_entries[spike_idx + 1].value
        ])
        assert cleaned.value < spike.value, 'Spike was not reduced'

    def test_pm25_lcs_correction_high_variance(self):
        base_time = timezone.now() - timedelta(minutes=5)

        ts = base_time.replace(second=0, microsecond=0)

        # Sensor 'a' has a high value, 'b' has a low value → high variance
        a_entry = entry_models.PM25.objects.create(
            monitor=self.monitor,
            timestamp=ts,
            sensor='a',
            value=Decimal('50.0'),
            position=self.monitor.position,
            location=self.monitor.location,
            stage=entry_models.PM25.Stage.RAW
        )
        b_entry = entry_models.PM25.objects.create(
            monitor=self.monitor,
            timestamp=ts,
            sensor='b',
            value=Decimal('10.0'),
            position=self.monitor.position,
            location=self.monitor.location,
            stage=entry_models.PM25.Stage.RAW
        )

        a_entry.refresh_from_db()
        b_entry.refresh_from_db()

        # Clean the 'a' entry
        cleaner = processors.PM25_LCS_Correction(a_entry)
        cleaned = cleaner.run()

        assert cleaned is not None
        assert cleaned.stage == entry_models.PM25.Stage.CORRECTED

        # Variance pct = ((50-10)^2 / 2) / 30 * 100 = ~26.6%
        # Should return the **lower** value (min of a/b)
        assert cleaned.value == b_entry.value

    def test_pm25_lcs_correction_low_variance(self):
        base_time = timezone.now() - timedelta(minutes=5)
        ts = base_time.replace(second=0, microsecond=0)

        a_entry = entry_models.PM25.objects.create(
            monitor=self.monitor,
            timestamp=ts,
            sensor='a',
            value=Decimal('25.0'),
            position=self.monitor.position,
            location=self.monitor.location,
            stage=entry_models.PM25.Stage.RAW
        )
        b_entry = entry_models.PM25.objects.create(
            monitor=self.monitor,
            timestamp=ts,
            sensor='b',
            value=Decimal('26.0'),
            position=self.monitor.position,
            location=self.monitor.location,
            stage=entry_models.PM25.Stage.RAW
        )

        a_entry.refresh_from_db()
        b_entry.refresh_from_db()

        cleaner = processors.PM25_LCS_Correction(a_entry)
        cleaned = cleaner.run()

        assert cleaned is not None
        expected = (a_entry.value + b_entry.value) / 2
        assert cleaned.value == expected

    def test_pm25_lcs_correction_falls_back_when_channel_a_flatlined(self):
        # Channel A is dead, stuck at 0.00. Channel B is healthy and varying.
        # Correction should discard A and fall back to B instead of
        # discarding the reading entirely.
        base_time = timezone.now() - timedelta(minutes=20)
        timestamps = [base_time + timedelta(minutes=2 * i) for i in range(11)]
        b_values = [5.3, 6.4, 6.6, 5.3, 5.6, 7.5, 6.4, 6.4, 6.3, 6.4, 5.9]

        a_entries = []
        b_entries = []
        for ts, bval in zip(timestamps, b_values):
            a = entry_models.PM25.objects.create(
                monitor=self.monitor,
                timestamp=ts,
                sensor='a',
                value=Decimal('0.00'),
                position=self.monitor.position,
                location=self.monitor.location,
                stage=entry_models.PM25.Stage.RAW,
            )
            b = entry_models.PM25.objects.create(
                monitor=self.monitor,
                timestamp=ts,
                sensor='b',
                value=Decimal(str(bval)),
                position=self.monitor.position,
                location=self.monitor.location,
                stage=entry_models.PM25.Stage.RAW,
            )
            a.refresh_from_db()
            b.refresh_from_db()
            a_entries.append(a)
            b_entries.append(b)

        mid = len(a_entries) // 2
        cleaner = processors.PM25_LCS_Correction(a_entries[mid])
        cleaned = cleaner.run()

        assert cleaned is not None
        assert cleaned.value == b_entries[mid].value

    def test_pm25_lcs_correction_falls_back_when_channel_a_out_of_bounds(self):
        # Channel A is pegged above the valid range. Channel B is healthy.
        # Correction should discard A and fall back to B.
        base_time = timezone.now() - timedelta(minutes=20)
        timestamps = [base_time + timedelta(minutes=2 * i) for i in range(11)]
        a_values = [3108.80, 3111.40, 3108.20, 3107.20, 3107.70, 3099.50, 3100.80, 3104.00, 3106.70, 3105.40, 3110.10]
        b_values = [4.5, 4.3, 4.8, 5.3, 4.3, 4.8, 4.6, 4.7, 4.2, 5.0, 4.9]

        a_entries = []
        b_entries = []
        for ts, aval, bval in zip(timestamps, a_values, b_values):
            a = entry_models.PM25.objects.create(
                monitor=self.monitor,
                timestamp=ts,
                sensor='a',
                value=Decimal(str(aval)),
                position=self.monitor.position,
                location=self.monitor.location,
                stage=entry_models.PM25.Stage.RAW,
            )
            b = entry_models.PM25.objects.create(
                monitor=self.monitor,
                timestamp=ts,
                sensor='b',
                value=Decimal(str(bval)),
                position=self.monitor.position,
                location=self.monitor.location,
                stage=entry_models.PM25.Stage.RAW,
            )
            a.refresh_from_db()
            b.refresh_from_db()
            a_entries.append(a)
            b_entries.append(b)

        mid = len(a_entries) // 2
        cleaner = processors.PM25_LCS_Correction(a_entries[mid])
        cleaned = cleaner.run()

        assert cleaned is not None
        assert cleaned.value == b_entries[mid].value

    def test_pm25_lcs_correction_discards_when_both_channels_bad(self):
        # Both channels are unusable (A out of bounds, B flatlined at a
        # nonzero value). The reading should still be discarded entirely.
        base_time = timezone.now() - timedelta(minutes=20)
        timestamps = [base_time + timedelta(minutes=2 * i) for i in range(11)]

        a_entries = []
        for ts in timestamps:
            a = entry_models.PM25.objects.create(
                monitor=self.monitor,
                timestamp=ts,
                sensor='a',
                value=Decimal('3500.00'),
                position=self.monitor.position,
                location=self.monitor.location,
                stage=entry_models.PM25.Stage.RAW,
            )
            b = entry_models.PM25.objects.create(
                monitor=self.monitor,
                timestamp=ts,
                sensor='b',
                value=Decimal('12.30'),
                position=self.monitor.position,
                location=self.monitor.location,
                stage=entry_models.PM25.Stage.RAW,
            )
            a.refresh_from_db()
            b.refresh_from_db()
            a_entries.append(a)

        mid = len(a_entries) // 2
        cleaner = processors.PM25_LCS_Correction(a_entries[mid])
        cleaned = cleaner.run()

        assert cleaned is None

    def test_pm25_lcs_correction_keeps_zeros_when_both_channels_read_zero(self):
        # Clean air: both channels read 0.00 for a long stretch. Neither
        # is dead, so the reading is 0 rather than discarded.
        base_time = timezone.now() - timedelta(minutes=20)
        timestamps = [base_time + timedelta(minutes=2 * i) for i in range(11)]

        a_entries = []
        for ts in timestamps:
            for sensor in ['a', 'b']:
                entry = entry_models.PM25.objects.create(
                    monitor=self.monitor,
                    timestamp=ts,
                    sensor=sensor,
                    value=Decimal('0.00'),
                    position=self.monitor.position,
                    location=self.monitor.location,
                    stage=entry_models.PM25.Stage.RAW,
                )
                entry.refresh_from_db()
                if sensor == 'a':
                    a_entries.append(entry)

        mid = len(a_entries) // 2
        cleaner = processors.PM25_LCS_Correction(a_entries[mid])
        cleaned = cleaner.run()

        assert cleaned is not None
        assert cleaned.value == 0

    def test_pm25_lcs_correction_keeps_zeros_when_other_channel_saturated(self):
        # Channel B is broken, pegged around 2,900 (above anything a
        # PMS5003 reports reliably). Channel A reads 0.00 through a
        # clean-air stretch. B must not be published in A's place, and
        # with nothing credible to contradict them, A's zeros stand.
        base_time = timezone.now() - timedelta(minutes=20)
        timestamps = [base_time + timedelta(minutes=2 * i) for i in range(11)]
        b_values = [2918.0, 2923.0, 2917.5, 2915.8, 2914.8, 2926.9, 2924.7, 2930.7, 2911.4, 2913.2, 2919.7]

        a_entries = []
        for ts, bval in zip(timestamps, b_values):
            a = entry_models.PM25.objects.create(
                monitor=self.monitor,
                timestamp=ts,
                sensor='a',
                value=Decimal('0.00'),
                position=self.monitor.position,
                location=self.monitor.location,
                stage=entry_models.PM25.Stage.RAW,
            )
            b = entry_models.PM25.objects.create(
                monitor=self.monitor,
                timestamp=ts,
                sensor='b',
                value=Decimal(str(bval)),
                position=self.monitor.position,
                location=self.monitor.location,
                stage=entry_models.PM25.Stage.RAW,
            )
            a.refresh_from_db()
            b.refresh_from_db()
            a_entries.append(a)

        mid = len(a_entries) // 2
        cleaner = processors.PM25_LCS_Correction(a_entries[mid])
        cleaned = cleaner.run()

        assert cleaned is not None
        assert cleaned.value == 0

    def test_pm25_epa_oct2021(self):
        now = timezone.now()

        entry_models.Humidity.objects.create(
            monitor=self.monitor,
            timestamp=now,
            sensor='a',
            value=Decimal('45.0'),
            position=self.monitor.position,
            location=self.monitor.location,
            stage=entry_models.PM25.Stage.RAW
        )

        pm25 = entry_models.PM25.objects.create(
            monitor=self.monitor,
            timestamp=now,
            sensor='a',
            value=Decimal('15.0'),
            position=self.monitor.position,
            location=self.monitor.location,
            stage=entry_models.PM25.Stage.CLEANED
        )

        correction = processors.PM25_EPA_Oct2021(pm25)
        assert correction.is_valid()

        calibrated = correction.run()
        assert calibrated is not None
        assert calibrated.value != pm25.value
        assert calibrated.stage == entry_models.PM25.Stage.CALIBRATED
        assert calibrated.processor == correction.name
        assert calibrated.monitor == self.monitor

    def seed_raw_history(self, monitor, timestamp, hours=2):
        '''Previous hourly RAW PM2.5 rows, so the BAM gap fallback doesn't apply.'''
        for h in range(1, hours + 1):
            entry_models.PM25.objects.create(
                monitor=monitor,
                timestamp=timestamp - timedelta(hours=h),
                value=Decimal('10'),
                stage=entry_models.PM25.Stage.RAW,
            )

    def make_bam(self):
        return BAM1022.objects.create(name='Test BAM', position='POINT(0 0)', county='Fresno')

    def raw_pm25(self, monitor, timestamp, value='12.5'):
        entry, _created = entry_models.PM25.objects.update_or_create(
            monitor=monitor,
            timestamp=timestamp,
            stage=entry_models.PM25.Stage.RAW,
            defaults={'value': Decimal(value)},
        )
        return entry

    def clean(self, monitor, timestamp, value='12.5'):
        return processors.PM25_FEM_Cleaner(self.raw_pm25(monitor, timestamp, value)).run()

    def test_fem_cleaner_discards_invalid(self):
        monitor = BAM1022.objects.create(name='Test BAM', position='POINT(0 0)', county='Fresno')
        now = timezone.now()

        # Should be discarded (< -10)
        entry = entry_models.PM25.objects.create(
            monitor=monitor,
            timestamp=now,
            value=Decimal('-15'),
            stage=entry_models.PM25.Stage.RAW
        )
        assert processors.PM25_FEM_Cleaner(entry).run() is None

    def test_fem_cleaner_clamps_to_zero(self):
        monitor = BAM1022.objects.create(name='Test BAM', position='POINT(0 0)', county='Fresno')
        now = timezone.now()
        self.seed_raw_history(monitor, now)

        # Should be clamped to 0
        entry = entry_models.PM25.objects.create(
            monitor=monitor,
            timestamp=now,
            value=Decimal('-5'),
            stage=entry_models.PM25.Stage.RAW
        )
        cleaned = processors.PM25_FEM_Cleaner(entry).run()
        assert cleaned is not None
        assert cleaned.value == 0
        assert cleaned.stage == entry_models.PM25.Stage.CLEANED

    def test_fem_cleaner_passes_valid(self):
        monitor = BAM1022.objects.create(name='Test BAM', position='POINT(0 0)', county='Fresno')
        now = timezone.now()
        self.seed_raw_history(monitor, now)

        # Should pass through
        entry = entry_models.PM25.objects.create(monitor=monitor, timestamp=now, value=Decimal('12.5'), stage=entry_models.PM25.Stage.RAW)
        cleaned = processors.PM25_FEM_Cleaner(entry).run()
        assert cleaned is not None
        assert cleaned.value == entry.value
        assert cleaned.stage == entry_models.PM25.Stage.CLEANED

    def test_fem_cleaner_max_valid_boundaries(self):
        monitor = self.make_bam()
        now = timezone.now().replace(minute=0, second=0, microsecond=0)
        self.seed_raw_history(monitor, now)
        assert self.clean(monitor, now, '2999.99').value == Decimal('2999.99')
        assert self.clean(monitor, now + timedelta(hours=1), '3000') is None
        assert self.clean(monitor, now + timedelta(hours=2), '99999') is None
        assert self.clean(monitor, now + timedelta(hours=3), '-10').value == 0

    def test_fem_cleaner_bam_drops_same_hour_alarm(self):
        monitor = self.make_bam()
        now = timezone.now().replace(minute=0, second=0, microsecond=0)
        self.seed_raw_history(monitor, now)
        BAMStatus.objects.create(monitor=monitor, timestamp=now, code=BAM1022.StatusCode.SENSOR_RANGE)
        assert self.clean(monitor, now) is None

    def test_fem_cleaner_bam_holdoff_after_power_failure(self):
        monitor = self.make_bam()
        base = timezone.now().replace(minute=0, second=0, microsecond=0)
        BAMStatus.objects.create(monitor=monitor, timestamp=base, code=BAM1022.StatusCode.POWER_FAILURE)
        self.seed_raw_history(monitor, base + timedelta(hours=4), hours=6)
        assert self.clean(monitor, base + timedelta(hours=1)) is None
        assert self.clean(monitor, base + timedelta(hours=2)) is None
        assert self.clean(monitor, base + timedelta(hours=3)) is not None

    def test_fem_cleaner_bam_holdoff_with_combined_code(self):
        monitor = self.make_bam()
        base = timezone.now().replace(minute=0, second=0, microsecond=0)
        code = BAM1022.StatusCode.TAPE_ADVANCE | BAM1022.StatusCode.MAINTENANCE
        BAMStatus.objects.create(monitor=monitor, timestamp=base, code=code)
        self.seed_raw_history(monitor, base + timedelta(hours=4), hours=6)
        assert self.clean(monitor, base + timedelta(hours=2)) is None
        assert self.clean(monitor, base + timedelta(hours=3)) is not None

    def test_fem_cleaner_bam_no_holdoff_after_non_holdoff_code(self):
        monitor = self.make_bam()
        base = timezone.now().replace(minute=0, second=0, microsecond=0)
        BAMStatus.objects.create(monitor=monitor, timestamp=base, code=BAM1022.StatusCode.TAPE_ADVANCE)
        self.seed_raw_history(monitor, base + timedelta(hours=4), hours=6)
        assert self.clean(monitor, base) is None
        assert self.clean(monitor, base + timedelta(hours=1)) is not None
        assert self.clean(monitor, base + timedelta(hours=2)) is not None

    def test_fem_cleaner_bam_gap_fallback(self):
        monitor = self.make_bam()
        now = timezone.now().replace(minute=0, second=0, microsecond=0)
        # Only the hour before; the one before that is missing.
        self.raw_pm25(monitor, now - timedelta(hours=1))
        assert self.clean(monitor, now) is None
        # Only two hours back; the previous hour is missing.
        other = BAM1022.objects.create(name='Other BAM', position='POINT(0 0)', county='Fresno')
        self.raw_pm25(other, now - timedelta(hours=2))
        assert self.clean(other, now) is None

    def test_fem_cleaner_bam_first_ever_data_is_dropped(self):
        # A monitor's first two hours have no history, so they are held off.
        monitor = self.make_bam()
        now = timezone.now().replace(minute=0, second=0, microsecond=0)
        assert self.clean(monitor, now) is None
        assert self.clean(monitor, now + timedelta(hours=1)) is None
        assert self.clean(monitor, now + timedelta(hours=2)) is not None

    def test_fem_cleaner_bam_without_statuses_keeps_history(self):
        monitor = self.make_bam()
        now = timezone.now().replace(minute=0, second=0, microsecond=0)
        self.seed_raw_history(monitor, now)
        assert self.clean(monitor, now) is not None

    def test_fem_cleaner_non_bam_monitor_unaffected(self):
        # No status/history hook: a lone entry with no prior rows is still kept.
        monitor = AirNow.objects.create(name='Test AirNow', position='POINT(0 0)', county='Fresno', location='outside')
        now = timezone.now()
        assert self.clean(monitor, now).value == Decimal('12.5')
        assert self.clean(monitor, now + timedelta(hours=1), '3000') is None


class EPAHumidityFallbackTests(TestCase):
    '''
    PM25_EPA_Oct2021 needs RH. When a PurpleAir's RH sensor fails (it
    reads a stuck 100, then nothing), the correction uses the county's
    median PurpleAir RH for the hour before, then EPA's suggested 50 %,
    instead of leaving the monitor without a calibrated reading.
    '''
    fixtures = ['purple-air.yaml']

    def setUp(self):
        from django.core.cache import cache
        cache.clear()
        self.now = timezone.now().replace(minute=30, second=0, microsecond=0)
        self.hour = self.now.replace(minute=0)
        self.monitor = self._in_county(PurpleAir.objects.get(sensor_id=8892))

    def tearDown(self):
        from django.core.cache import cache
        cache.clear()

    def _in_county(self, monitor, county='Fresno'):
        # Monitor.save() derives county from position, and the regions
        # aren't loaded here.
        from camp.apps.monitors.models import Monitor
        Monitor.objects.filter(id=monitor.id).update(county=county)
        monitor.county = county
        return monitor

    def _neighbor(self, sensor_id, county='Fresno', location=PurpleAir.LOCATION.outside):
        monitor = PurpleAir.objects.create(name=f'Neighbor {sensor_id}', sensor_id=sensor_id,
            position=self.monitor.position, location=location)
        return self._in_county(monitor, county)

    def _humidity(self, monitor, value, timestamp):
        return entry_models.Humidity.objects.create(
            monitor=monitor, timestamp=timestamp, value=Decimal(value),
            position=monitor.position, location=monitor.location,
            stage=entry_models.Humidity.Stage.RAW,
        )

    def _calibrate(self, pm25='15.0'):
        entry = entry_models.PM25.objects.create(
            monitor=self.monitor, timestamp=self.now, sensor='', value=Decimal(pm25),
            position=self.monitor.position, location=self.monitor.location,
            stage=entry_models.PM25.Stage.CLEANED,
        )
        processor = processors.PM25_EPA_Oct2021(entry)
        return processor, processor.run()

    def _expected(self, rh, pm25='15.0'):
        return processors.PM25_EPA_Oct2021.get_correction(None, Decimal(pm25), Decimal(rh))

    def test_uses_the_monitors_own_humidity(self):
        self._humidity(self.monitor, '30.0', self.now)
        self._humidity(self._neighbor(90001), '80.0', self.hour - timedelta(minutes=30))
        processor, calibrated = self._calibrate()
        assert processor.get_humidity() == Decimal('30.0')
        assert calibrated.value == self._expected('30.0')

    def test_missing_humidity_uses_the_county_median_for_the_hour_before(self):
        for sensor_id, value in [(90001, '60.0'), (90002, '70.0'), (90003, '80.0')]:
            self._humidity(self._neighbor(sensor_id), value, self.hour - timedelta(minutes=30))
        processor, calibrated = self._calibrate()
        assert processor.get_humidity() == Decimal('70.0')
        assert calibrated.value == self._expected('70.0')

    def test_stuck_humidity_counts_as_missing(self):
        self._humidity(self.monitor, '100.0', self.now)
        self._humidity(self._neighbor(90001), '65.0', self.hour - timedelta(minutes=30))
        processor, calibrated = self._calibrate()
        assert processor.get_humidity() == Decimal('65.0')

    def test_county_median_skips_stuck_indoor_and_other_hour_or_county_neighbors(self):
        before = self.hour - timedelta(minutes=30)
        self._humidity(self._neighbor(90001), '40.0', before)
        self._humidity(self._neighbor(90002), '100.0', before)  # stuck
        self._humidity(self._neighbor(90003), '90.0', self.hour - timedelta(hours=2))  # too old
        self._humidity(self._neighbor(90004), '90.0', self.hour + timedelta(minutes=5))  # this hour
        self._humidity(self._neighbor(90005, county='Kern'), '90.0', before)
        self._humidity(self._neighbor(90006, location=PurpleAir.LOCATION.inside), '90.0', before)
        processor, _ = self._calibrate()
        assert processor.get_humidity() == Decimal('40.0')

    def test_no_county_neighbors_uses_fifty_percent(self):
        processor, calibrated = self._calibrate()
        assert processor.get_humidity() == Decimal('50')
        assert calibrated.value == self._expected('50')

    def test_no_county_uses_fifty_percent(self):
        self._in_county(self.monitor, county='')
        self._humidity(self._neighbor(90001), '70.0', self.hour - timedelta(minutes=30))
        processor, _ = self._calibrate()
        assert processor.get_humidity() == Decimal('50')

    def test_county_median_is_cached_per_hour(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        from camp.apps.calibrations.core.processors.pm25.epa import county_humidity

        self._humidity(self._neighbor(90001), '70.0', self.hour - timedelta(minutes=30))
        assert county_humidity('Fresno', self.now) == Decimal('70.0')
        assert county_humidity('Kern', self.now) is None
        with CaptureQueriesContext(connection) as ctx:
            assert county_humidity('Fresno', self.now + timedelta(minutes=10)) == Decimal('70.0')
            assert county_humidity('Kern', self.now) is None
        assert len(ctx.captured_queries) == 0

    def test_county_cache_key_is_memcached_safe(self):
        import warnings
        from django.core.cache import CacheKeyWarning
        from camp.apps.calibrations.core.processors.pm25.epa import county_humidity

        self._humidity(self._neighbor(90001, county='San Joaquin'), '70.0', self.hour - timedelta(minutes=30))
        with warnings.catch_warnings():
            warnings.simplefilter('error', CacheKeyWarning)
            assert county_humidity('San Joaquin', self.now) == Decimal('70.0')
            assert county_humidity('San Joaquin', self.now) == Decimal('70.0')


class _AlwaysDuplicateProcessor(BaseProcessor):
    '''Minimal stand-in processor: process() returns a clone that will always
    collide with an existing entry, to exercise the "already exists" path of
    BaseProcessor.run() without depending on a specific real processor's math.
    '''
    entry_model = entry_models.PM25
    required_stage = entry_models.PM25.Stage.RAW
    next_stage = entry_models.PM25.Stage.CORRECTED
    required_context = []

    def process(self):
        return self.build_entry(value=self.entry.value)


class BaseProcessorRunIdempotencyTests(TestCase):
    fixtures = ['purple-air.yaml']

    def setUp(self):
        self.monitor = PurpleAir.objects.first()
        self.raw = entry_models.PM25.objects.create(
            monitor=self.monitor, sensor='a', timestamp='2023-01-01T00:00:00Z',
            location=self.monitor.location, stage=entry_models.PM25.Stage.RAW,
            processor='', value=Decimal('10.00'),
        )
        self.existing_corrected = entry_models.PM25.objects.create(
            monitor=self.monitor, sensor='a', timestamp=self.raw.timestamp,
            location=self.monitor.location, stage=entry_models.PM25.Stage.CORRECTED,
            processor='_AlwaysDuplicateProcessor', value=Decimal('10.00'), origin=self.raw,
        )

    def test_run_returns_existing_entry_instead_of_none(self):
        processor = _AlwaysDuplicateProcessor(self.raw)
        result = processor.run()
        assert result is not None
        assert result.pk == self.existing_corrected.pk

    def test_run_does_not_create_a_duplicate(self):
        processor = _AlwaysDuplicateProcessor(self.raw)
        processor.run()
        count = entry_models.PM25.objects.filter(
            monitor=self.monitor, timestamp=self.raw.timestamp,
            sensor='a', stage=entry_models.PM25.Stage.CORRECTED,
        ).count()
        assert count == 1

    def test_run_updates_existing_entry_in_place_when_value_differs(self):
        # Simulate a data correction or algorithm change: the RAW value (and
        # therefore what the processor computes) is now different from what
        # the existing CORRECTED row was saved with.
        self.raw.value = Decimal('25.00')
        self.raw.save()

        processor = _AlwaysDuplicateProcessor(self.raw)
        result = processor.run()

        assert result.pk == self.existing_corrected.pk
        assert result.value == Decimal('25.00')

        self.existing_corrected.refresh_from_db()
        assert self.existing_corrected.value == Decimal('25.00')

        # Still exactly one row — an upsert, not a new duplicate.
        count = entry_models.PM25.objects.filter(
            monitor=self.monitor, timestamp=self.raw.timestamp,
            sensor='a', stage=entry_models.PM25.Stage.CORRECTED,
        ).count()
        assert count == 1

    def test_run_does_not_rewrite_a_row_that_only_differs_by_rounding(self):
        # A freshly computed value carries more places than the column keeps.
        self.raw.value = Decimal('10.001')
        with patch.object(entry_models.PM25, 'save') as save:
            result = _AlwaysDuplicateProcessor(self.raw).run()
        assert result.pk == self.existing_corrected.pk
        save.assert_not_called()

    def test_run_still_creates_when_nothing_exists(self):
        self.existing_corrected.delete()
        processor = _AlwaysDuplicateProcessor(self.raw)
        result = processor.run()
        assert result is not None
        assert result.pk is not None
        assert entry_models.PM25.objects.filter(
            monitor=self.monitor, timestamp=self.raw.timestamp,
            sensor='a', stage=entry_models.PM25.Stage.CORRECTED,
        ).count() == 1


class PM25LCSDeadChannelTests(TestCase):
    '''
    A dead channel reads near zero, jittering just enough (0.1-2.1) that
    the repeat test doesn't catch it, while the other channel reads real
    PM. Values are from PurpleAir 62137, 2026-12-07 02:30-02:50 Pacific.
    '''
    fixtures = ['purple-air.yaml']

    DEAD_A = [1.4, 0.0, 0.5, 1.2, 0.0, 0.3, 0.5, 0.1, 0.1, 0.0, 0.2]
    LIVE_B = [36.0, 39.5, 40.8, 38.6, 37.3, 42.1, 49.6, 34.8, 39.5, 46.5, 50.1]

    def setUp(self):
        self.monitor = PurpleAir.objects.get(sensor_id=8892)
        self.start = timezone.now() - timedelta(minutes=30)

    def create_pairs(self, a_values, b_values):
        pairs = []
        for i, (a, b) in enumerate(zip(a_values, b_values)):
            ts = self.start + timedelta(minutes=2 * i)
            pair = []
            for sensor, value in [('a', a), ('b', b)]:
                entry = entry_models.PM25.objects.create(
                    monitor=self.monitor,
                    timestamp=ts,
                    sensor=sensor,
                    value=Decimal(str(value)),
                    position=self.monitor.position,
                    location=self.monitor.location,
                    stage=entry_models.PM25.Stage.RAW,
                )
                entry.refresh_from_db()
                pair.append(entry)
            pairs.append(pair)
        return pairs

    def correct(self, entry):
        return processors.PM25_LCS_Correction(entry).run()

    def test_uses_live_channel_when_other_reads_near_zero(self):
        pairs = self.create_pairs(self.DEAD_A, self.LIVE_B)
        a, b = pairs[6]

        corrected = self.correct(a)

        assert corrected is not None
        assert corrected.value == b.value

    def test_uses_live_channel_on_the_latest_reading(self):
        # At ingest there are no later readings yet.
        pairs = self.create_pairs(self.DEAD_A, self.LIVE_B)
        a, b = pairs[-1]

        corrected = self.correct(a)

        assert corrected is not None
        assert corrected.value == b.value

    def test_dead_channel_b_falls_back_to_a(self):
        pairs = self.create_pairs(self.LIVE_B, self.DEAD_A)
        a, b = pairs[6]

        corrected = self.correct(a)

        assert corrected is not None
        assert corrected.value == a.value

    def test_brief_divergence_still_takes_the_lower_channel(self):
        # Both channels agree, then diverge for one reading: not a dead channel.
        a_values = [38.0, 40.1, 39.2, 41.0, 39.8, 0.4]
        b_values = [37.5, 40.6, 38.8, 40.2, 40.3, 42.0]
        pairs = self.create_pairs(a_values, b_values)
        a, b = pairs[-1]

        corrected = self.correct(a)

        assert corrected.value == a.value

    def test_low_readings_on_the_other_channel_take_the_lower_channel(self):
        # B reads only a few ug/m3 more than a near-zero A: plausible clean
        # air with a noisy channel, so the lower reading still wins.
        a_values = [0.4, 0.0, 0.8, 0.2, 0.0, 0.5, 0.3]
        b_values = [4.1, 5.0, 3.8, 4.6, 5.2, 4.4, 4.9]
        pairs = self.create_pairs(a_values, b_values)
        a, b = pairs[-1]

        corrected = self.correct(a)

        assert corrected.value == a.value

    def test_old_readings_do_not_count_toward_a_dead_channel(self):
        # The near-zero stretch is from long ago; only the current reading
        # diverges in the recent window.
        pairs = self.create_pairs(self.DEAD_A[:5], self.LIVE_B[:5])
        entry_models.PM25.objects.filter(monitor=self.monitor).update(
            timestamp=models.F('timestamp') - timedelta(hours=3)
        )
        a, b = self.create_pairs([0.2], [45.0])[0]

        corrected = self.correct(a)

        assert corrected.value == a.value
