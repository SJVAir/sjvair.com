from io import StringIO

import pytest

from django.contrib.auth import get_user_model
from django.core.management import CommandError, call_command
from django.test import TestCase, override_settings

User = get_user_model()

TUTORIAL_PHONE = '+15595550100'
OTHER_PHONE = '+15595550199'


class SeedTutorialDataTests(TestCase):
    def make_user(self, phone, email):
        return User.objects.create_user(email=email, phone=phone, password='x')

    @override_settings(DEBUG=True)
    def test_seed_resets_only_the_tutorial_account(self):
        self.make_user(TUTORIAL_PHONE, 'tutorial@example.com')
        self.make_user(OTHER_PHONE, 'other@example.com')
        out = StringIO()
        call_command('seed_tutorial_data', stdout=out)
        assert not User.objects.filter(phone=TUTORIAL_PHONE).exists()
        assert User.objects.filter(phone=OTHER_PHONE).exists()
        assert 'deleted tutorial account' in out.getvalue()
        assert 'warning: no monitors with recent data' in out.getvalue()

    @override_settings(DEBUG=True)
    def test_seed_phone_option(self):
        self.make_user(TUTORIAL_PHONE, 'tutorial@example.com')
        self.make_user(OTHER_PHONE, 'other@example.com')
        call_command('seed_tutorial_data', phone=OTHER_PHONE, stdout=StringIO())
        assert User.objects.filter(phone=TUTORIAL_PHONE).exists()
        assert not User.objects.filter(phone=OTHER_PHONE).exists()

    @override_settings(DEBUG=False)
    def test_seed_refuses_without_debug(self):
        with pytest.raises(CommandError):
            call_command('seed_tutorial_data')
