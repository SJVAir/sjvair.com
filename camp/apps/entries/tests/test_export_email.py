from datetime import date
from unittest.mock import patch

import pandas as pd

from django.core import mail
from django.test import TestCase, override_settings

from camp.apps.entries.tasks import data_export
from camp.apps.monitors.purpleair.models import PurpleAir


@override_settings(
    EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend',
    DOMAIN='https://www.example.org',
)
class ExportReadyEmailTests(TestCase):
    fixtures = ['purple-air.yaml']

    def setUp(self):
        self.monitor = PurpleAir.objects.get(sensor_id=8892)

    def export(self, **kwargs):
        frame = pd.DataFrame({'timestamp': ['2025-01-01'], 'pm25': [1.0]})
        with patch.object(PurpleAir, 'get_expanded_entries', return_value=frame):
            return data_export.call_local(
                self.monitor.pk, date(2025, 1, 1), date(2025, 1, 2), **kwargs,
            )

    def test_sends_export_email(self):
        result = self.export(email='me@example.com')
        assert result['status'] == 'complete'
        assert len(mail.outbox) == 1
        message = mail.outbox[0]
        assert message.subject == f'Your SJVAir data export for "{self.monitor.name}" is ready'
        assert message.to == ['me@example.com']
        assert result['url'] in message.body
        html = message.alternatives[0][0]
        assert result['url'] in html
        assert f'https://www.example.org/monitor/{self.monitor.pk}' in html

    def test_no_email_without_address(self):
        self.export()
        assert len(mail.outbox) == 0

    def test_subject_keeps_quotes(self):
        self.monitor.name = 'Joe\'s "Yard"'
        self.monitor.save()
        self.export(email='me@example.com')
        subject = mail.outbox[0].subject
        assert subject == 'Your SJVAir data export for "Joe\'s "Yard"" is ready'
        assert '&quot;' not in subject and '&#x27;' not in subject
