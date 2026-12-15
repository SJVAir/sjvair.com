import json
import tempfile
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.utils import timezone

from camp.apps.accounts import tasks as accounts_tasks
from camp.apps.alerts import tasks as alerts_tasks
from camp.apps.alerts.models import Alert, Notification
from camp.apps.entries.levels import AQLevel
from camp.apps.entries.models import PM25
from camp.apps.monitors.purpleair.models import PurpleAir
from camp.utils import sms

User = get_user_model()
USG = AQLevel.scale.UNHEALTHY_SENSITIVE


class LocmemBackendTests(TestCase):
    def setUp(self):
        sms.outbox.clear()

    @override_settings(SMS_BACKEND='camp.utils.sms.LocmemBackend')
    def test_send_captures_message(self):
        message = sms.send_sms('+15595550100', 'hello', status_callback='https://x.test/cb')
        assert len(sms.outbox) == 1
        record = sms.outbox[0]
        assert record['to'] == '+15595550100'
        assert record['body'] == 'hello'
        assert record['kwargs'] == {'status_callback': 'https://x.test/cb'}
        assert record['sent_at']
        assert message.sid.startswith('SMfile')
        assert message.status == 'sent'


class FileBackendTests(TestCase):
    def test_send_writes_json_file(self):
        with tempfile.TemporaryDirectory() as tmp, \
                override_settings(SMS_BACKEND='camp.utils.sms.FileBackend', SMS_FILE_PATH=tmp + '/sms'):
            first = sms.send_sms('+15595550100', 'one')
            sms.send_sms('+15595550100', 'two')
            from pathlib import Path
            files = sorted(Path(tmp, 'sms').glob('*.json'))
            assert len(files) == 2
            assert files[0].name.endswith('-0100.json')
            data = json.loads(files[0].read_text())
            assert data['to'] == '+15595550100'
            assert data['body'] == 'one'
            assert data['kwargs'] == {}
            assert json.loads(files[1].read_text())['body'] == 'two'
            assert first.sid.startswith('SMfile')
            assert first.status == 'sent'


class TwilioBackendTests(TestCase):
    @override_settings(
        SMS_BACKEND='camp.utils.sms.TwilioBackend',
        TWILIO_ACCOUNT_SID='ACtest',
        TWILIO_AUTH_TOKEN='token',
        TWILIO_PHONE_NUMBERS=['+15595550123'],
    )
    @mock.patch('camp.utils.sms.twilio.rest.Client')
    def test_passes_arguments_to_client(self, client_class):
        result = sms.send_sms('+15595550100', 'hello', status_callback='https://x.test/cb')
        client_class.assert_called_once_with('ACtest', 'token')
        client_class.return_value.messages.create.assert_called_once_with(
            to='+15595550100',
            from_='+15595550123',
            body='hello',
            status_callback='https://x.test/cb',
        )
        assert result is client_class.return_value.messages.create.return_value


@override_settings(SMS_BACKEND='camp.utils.sms.LocmemBackend')
class TasksUseBackendTests(TestCase):
    fixtures = ['users.yaml']

    def setUp(self):
        sms.outbox.clear()
        self.user = User.objects.get(email='user@sjvair.com')

    def test_send_sms_message_goes_through_backend(self):
        accounts_tasks.send_sms_message.call_local(self.user.phone, 'hi there')
        assert [(m['to'], m['body']) for m in sms.outbox] == [(str(self.user.phone), 'hi there')]



@override_settings(SMS_BACKEND='camp.utils.sms.LocmemBackend')
class AlertNotificationUsesBackendTests(TestCase):
    fixtures = ['users.yaml', 'purple-air.yaml']

    def setUp(self):
        sms.outbox.clear()

    def test_send_alert_notification_goes_through_backend(self):
        user = User.objects.get(email='user@sjvair.com')
        user.phone_verified = True
        user.sms_blocked = False
        user.save()
        monitor = PurpleAir.objects.get(sensor_id=8892)
        alert = Alert.objects.create(monitor=monitor, entry_type=PM25.entry_type, start_time=timezone.now())
        update = alert.create_update(USG)
        notification = Notification.objects.create(
            alert_update=update, user=user, level='unhealthy_sensitive', message='Air is bad',
        )
        alerts_tasks.send_alert_notification.call_local(notification.pk)
        notification.refresh_from_db()
        assert notification.status == Notification.Status.SENT
        assert notification.provider_id.startswith('SMfile')
        assert len(sms.outbox) == 1
        assert sms.outbox[0]['body'] == 'Air is bad'
        assert sms.outbox[0]['kwargs']['status_callback'].startswith('https://www.sjvair.com/')
