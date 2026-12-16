from datetime import timedelta
from unittest.mock import patch

import requests

from django.core import mail
from django.test import TestCase, override_settings
from django.utils import timezone
from constance.test import override_config

from camp.apps.tempo.models import Granule
from camp.apps.tempo.tasks import fetch_tempo, fetch_tempo_final, check_earthdata_token_expiry
from camp.utils.datetime import localtime
from camp.settings.base import EARTHDATA_TOKEN_NOT_SET


class FetchTempoTests(TestCase):
    @patch('camp.apps.tempo.tasks.sync_granule')
    def test_fetch_tempo_syncs_current_hour_for_every_product(self, mock_sync):
        fetch_tempo.call_local()

        products_synced = {call.args[0] for call in mock_sync.call_args_list}
        assert products_synced == {p for p, _ in Granule.Product.choices}
        assert mock_sync.call_count == len(Granule.Product.choices)

    @patch('camp.apps.tempo.tasks.sync_granule')
    def test_fetch_tempo_uses_top_of_the_hour(self, mock_sync):
        fetch_tempo.call_local()

        timestamps = {call.args[1] for call in mock_sync.call_args_list}
        assert len(timestamps) == 1
        timestamp = timestamps.pop()
        assert timestamp.minute == 0 and timestamp.second == 0

    @patch('camp.apps.tempo.tasks.sync_granule')
    def test_fetch_tempo_targets_a_lookback_hour_not_the_current_hour(self, mock_sync):
        # NASA's NRT latency is ~180 min -- the current hour's data can't
        # exist yet, so fetch_tempo must target a past hour, not "now".
        fetch_tempo.call_local()

        timestamp = {call.args[1] for call in mock_sync.call_args_list}.pop()
        now_hour = timezone.now().replace(minute=0, second=0, microsecond=0)
        assert timestamp == now_hour - timedelta(hours=3)

    @patch('camp.apps.tempo.tasks.sync_granule')
    def test_fetch_tempo_continues_past_a_single_product_failure(self, mock_sync):
        mock_sync.side_effect = [RuntimeError('NASA hiccup')] + [None] * 10

        fetch_tempo.call_local()

        assert mock_sync.call_count == len(Granule.Product.choices)


class FetchTempoFinalTests(TestCase):
    @patch('camp.apps.tempo.tasks.sync_granule')
    def test_fetch_tempo_final_syncs_all_24_hours_of_yesterday_for_every_product(self, mock_sync):
        fetch_tempo_final.call_local()

        assert mock_sync.call_count == 24 * len(Granule.Product.choices)

        yesterday = (localtime() - timedelta(days=1)).date()
        # Compare in LA-local time, not UTC -- "yesterday" is an LA-calendar
        # concept here, and each timestamp's raw UTC .date() would disagree
        # with it for the hours before/after LA midnight.
        dates_synced = {localtime(call.args[1]).date() for call in mock_sync.call_args_list}
        assert dates_synced == {yesterday}

    @patch('camp.apps.tempo.tasks.sync_granule')
    def test_fetch_tempo_final_continues_past_individual_hour_failures(self, mock_sync):
        mock_sync.side_effect = [RuntimeError('NASA hiccup')] + [None] * 200

        fetch_tempo_final.call_local()

        assert mock_sync.call_count == 24 * len(Granule.Product.choices)


class SyncTempoReprocessingTests(TestCase):
    @patch('camp.apps.tempo.tasks.sync_granule')
    def test_resyncs_rolling_90_day_window_for_every_product(self, mock_sync):
        from camp.apps.tempo.tasks import sync_tempo_reprocessing

        sync_tempo_reprocessing.call_local()

        assert mock_sync.call_count == 90 * 24 * len(Granule.Product.choices)


def unauthorized_error():
    response = requests.Response()
    response.status_code = 401
    return requests.HTTPError('401 Client Error: Unauthorized', response=response)


class AuthFailureStopsSyncTests(TestCase):
    '''
    An expired Earthdata token fails every request the same way; a run must
    stop at the first 401 and report it once, not once per product-hour
    (the 90-day resync alone is ~13k calls).
    '''

    @patch('camp.apps.tempo.tasks.sentry_sdk.capture_exception')
    @patch('camp.apps.tempo.tasks.sync_granule')
    def test_fetch_tempo_stops_at_first_unauthorized(self, mock_sync, mock_capture):
        mock_sync.side_effect = unauthorized_error()

        fetch_tempo.call_local()

        assert mock_sync.call_count == 1
        assert mock_capture.call_count == 1

    @patch('camp.apps.tempo.tasks.sentry_sdk.capture_exception')
    @patch('camp.apps.tempo.tasks.sync_granule')
    def test_fetch_tempo_final_stops_at_first_unauthorized(self, mock_sync, mock_capture):
        mock_sync.side_effect = unauthorized_error()

        fetch_tempo_final.call_local()

        assert mock_sync.call_count == 1
        assert mock_capture.call_count == 1

    @patch('camp.apps.tempo.tasks.sentry_sdk.capture_exception')
    @patch('camp.apps.tempo.tasks.sync_granule')
    def test_sync_tempo_reprocessing_stops_at_first_unauthorized(self, mock_sync, mock_capture):
        from camp.apps.tempo.tasks import sync_tempo_reprocessing
        mock_sync.side_effect = unauthorized_error()

        sync_tempo_reprocessing.call_local()

        assert mock_sync.call_count == 1
        assert mock_capture.call_count == 1

    @patch('camp.apps.tempo.tasks.sentry_sdk.capture_exception')
    @patch('camp.apps.tempo.tasks.sync_granule')
    def test_other_http_errors_do_not_stop_the_run(self, mock_sync, mock_capture):
        response = requests.Response()
        response.status_code = 503
        mock_sync.side_effect = [requests.HTTPError('503', response=response)] + [None] * 10

        fetch_tempo.call_local()

        assert mock_sync.call_count == len(Granule.Product.choices)
        assert mock_capture.call_count == 1


class ForbiddenProductTests(TestCase):
    '''
    A 403 can apply to one collection only, so it drops that product for the
    rest of the run (reported once) and the other products keep syncing.
    '''

    @patch('camp.apps.tempo.tasks.sentry_sdk.capture_exception')
    @patch('camp.apps.tempo.tasks.sync_granule')
    def test_forbidden_product_is_skipped_and_the_rest_sync(self, mock_sync, mock_capture):
        from camp.apps.tempo.tasks import PRODUCTS, sync_granules
        forbidden = PRODUCTS[0]
        response = requests.Response()
        response.status_code = 403

        def sync(product, timestamp):
            if product == forbidden:
                raise requests.HTTPError('403', response=response)

        mock_sync.side_effect = sync
        hours = [localtime().replace(minute=0, second=0, microsecond=0) - timedelta(hours=h) for h in range(3)]

        sync_granules(hours)

        calls = [call.args for call in mock_sync.call_args_list]
        assert [c for c in calls if c[0] == forbidden] == [(forbidden, hours[0])]
        for product in PRODUCTS[1:]:
            assert [c[1] for c in calls if c[0] == product] == hours
        assert mock_capture.call_count == 1


class CheckEarthdataTokenExpiryTests(TestCase):
    @override_config(EARTHDATA_TOKEN_EXPIRES_AT=EARTHDATA_TOKEN_NOT_SET)
    def test_sends_no_email_when_renewal_has_never_run(self):
        check_earthdata_token_expiry.call_local()

        assert len(mail.outbox) == 0

    def test_sends_no_email_when_expiry_is_far_away(self):
        far_future = localtime() + timedelta(days=45)
        with override_config(EARTHDATA_TOKEN_EXPIRES_AT=far_future):
            check_earthdata_token_expiry.call_local()

        assert len(mail.outbox) == 0

    @override_settings(
        TEMPO_ALERT_EMAILS=['ops@example.com'],
        EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend',
    )
    def test_subject_pluralizes_and_sender_is_server(self):
        from django.conf import settings
        for days, subject in [(1, 'TEMPO Earthdata token expires in 1 day'),
                              (5, 'TEMPO Earthdata token expires in 5 days')]:
            mail.outbox.clear()
            with override_config(EARTHDATA_TOKEN_EXPIRES_AT=localtime() + timedelta(days=days)):
                check_earthdata_token_expiry.call_local()
            assert mail.outbox[0].subject == subject
            assert mail.outbox[0].to == ['ops@example.com']
            assert mail.outbox[0].from_email == settings.SERVER_EMAIL
            assert mail.outbox[0].alternatives

    @override_settings(TEMPO_ALERT_EMAILS=[])
    def test_no_recipients_sends_nothing(self):
        with override_config(EARTHDATA_TOKEN_EXPIRES_AT=localtime() + timedelta(days=5)):
            check_earthdata_token_expiry.call_local()
        assert len(mail.outbox) == 0

    @override_settings(TEMPO_ALERT_EMAILS=['ops@example.com'])
    def test_sends_an_email_when_within_ten_days_of_expiry(self):
        soon = localtime() + timedelta(days=5)
        with override_config(EARTHDATA_TOKEN_EXPIRES_AT=soon):
            check_earthdata_token_expiry.call_local()

        assert len(mail.outbox) == 1
        assert mail.outbox[0].to == ['ops@example.com']
        assert 'renew_earthdata_token' in mail.outbox[0].body

    def test_sends_no_email_when_already_expired_hours_ago_within_the_same_day(self):
        # Comparison is by .date(), not exact timestamp -- expiring
        # earlier today still counts as "0 days left", inside the window.
        just_expired = localtime() - timedelta(hours=2)
        with override_config(EARTHDATA_TOKEN_EXPIRES_AT=just_expired):
            check_earthdata_token_expiry.call_local()

        assert len(mail.outbox) == 1
