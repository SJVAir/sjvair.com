import os
from io import StringIO
from unittest import mock

import pytest

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.exceptions import ImproperlyConfigured
from django.core.management import CommandError, call_command
from django.test import TestCase, override_settings

from camp.apps.accounts.tasks import send_sms_message
from camp.apps.tutorials.mode import check_tutorial_mode, tutorial_mode_active

User = get_user_model()

TUTORIAL_PHONE = '+15595550100'
OTHER_PHONE = '+15595550199'


class TutorialModeTests(TestCase):
    def setUp(self):
        cache.clear()

    def make_user(self, phone, email):
        return User.objects.create_user(email=email, phone=phone, password='x')

    def test_check_refuses_without_debug(self):
        with pytest.raises(ImproperlyConfigured):
            check_tutorial_mode(enabled=True, debug=False)
        check_tutorial_mode(enabled=True, debug=True)
        check_tutorial_mode(enabled=False, debug=False)

    def test_check_refuses_on_deployed_host(self):
        with pytest.raises(ImproperlyConfigured):
            check_tutorial_mode(enabled=True, debug=True, deployed=True)
        check_tutorial_mode(enabled=False, debug=True, deployed=True)

    @override_settings(TUTORIAL_MODE=True, DEBUG=True)
    def test_mode_inactive_on_deployed_host(self):
        with mock.patch.dict(os.environ, {'DYNO': 'web.1'}):
            assert tutorial_mode_active() is False

    @override_settings(TUTORIAL_MODE=True, DEBUG=False)
    def test_mode_inactive_without_debug(self):
        assert tutorial_mode_active() is False

    @override_settings(TUTORIAL_MODE=True, DEBUG=True, TUTORIAL_VERIFICATION_CODE='123456')
    def test_verification_code_is_fixed(self):
        user = self.make_user(TUTORIAL_PHONE, 'fixed@example.com')
        with mock.patch('camp.apps.accounts.tasks.send_sms_message'):
            user.send_phone_verification_code()
        assert user.check_phone_verification_code('123456')

    @override_settings(TUTORIAL_MODE=False, DEBUG=True)
    def test_verification_code_random_when_off(self):
        user = self.make_user(TUTORIAL_PHONE, 'random@example.com')
        with mock.patch('camp.apps.accounts.tasks.send_sms_message'), \
                mock.patch('camp.apps.accounts.models.random.choice', return_value='7'):
            user.send_phone_verification_code()
        assert user.check_phone_verification_code('777777')

    @override_settings(TUTORIAL_MODE=True, DEBUG=True)
    def test_sms_is_logged_not_sent(self):
        with mock.patch('twilio.rest.Client') as client_mock:
            with self.assertLogs('camp.apps.accounts.tasks', level='INFO') as logs:
                send_sms_message.call_local(TUTORIAL_PHONE, 'hello')
        assert not client_mock.called
        output = '\n'.join(logs.output)
        assert '...0100' in output
        assert 'hello' in output

    @override_settings(TUTORIAL_MODE=False, DEBUG=True)
    def test_sms_goes_to_twilio_when_off(self):
        with mock.patch('twilio.rest.Client') as client_mock:
            send_sms_message.call_local(TUTORIAL_PHONE, 'hello')
        assert client_mock.return_value.messages.create.called

    @override_settings(DEBUG=True, TUTORIAL_PHONE_NUMBER=TUTORIAL_PHONE)
    def test_seed_resets_only_the_tutorial_account(self):
        self.make_user(TUTORIAL_PHONE, 'tutorial@example.com')
        self.make_user(OTHER_PHONE, 'other@example.com')
        out = StringIO()
        call_command('seed_tutorial_data', stdout=out)
        assert not User.objects.filter(phone=TUTORIAL_PHONE).exists()
        assert User.objects.filter(phone=OTHER_PHONE).exists()
        assert 'deleted tutorial account' in out.getvalue()
        assert 'warning: no monitors with recent data' in out.getvalue()

    @override_settings(DEBUG=False)
    def test_seed_refuses_without_debug(self):
        with pytest.raises(CommandError):
            call_command('seed_tutorial_data')
