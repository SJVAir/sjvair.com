from unittest.mock import patch

from django.core import mail
from django.test import TestCase, override_settings

from django_recaptcha.fields import ReCaptchaField

from camp.apps.contact.forms import ContactForm


class SiteChromeTests(TestCase):
    def test_landmarks_and_labels(self):
        for url in ['/', '/about/', '/alerts/', '/contact/']:
            response = self.client.get(url, follow=True)
            assert response.status_code == 200, url
            html = response.content.decode()
            assert html.count('<main') == 1, url
            assert '<main id="main"' in html
            assert 'class="skip-link" href="#main"' in html
            assert 'id="id_translate" aria-label="Language"' in html
            assert '<h4' not in html


class ReportPrefillTests(TestCase):
    URL = '/contact/'

    def get(self, page, topic='Report'):
        params = {'page': page}
        if topic:
            params['topic'] = topic
        return self.client.get(self.URL, params).context['form']

    def test_report_prefill(self):
        page = 'https://testserver/workspace/shared/abc123'
        form = self.get(page)
        assert form.initial['topic'] == 'Report'
        assert form.initial['subject'] == 'Report a shared dashboard'
        assert form.initial['message'].startswith(f'Page: {page}')
        assert 'Report' in dict(form.fields['topic'].choices)

    def test_relative_page_accepted(self):
        form = self.get('/workspace/shared/abc123')
        assert form.initial['message'].startswith('Page: /workspace/shared/abc123')

    def test_foreign_page_ignored(self):
        for page in [
            'https://evil.com/workspace/shared/abc',
            '//evil.com/workspace/shared/abc',
            'javascript:alert(1)//workspace/shared/abc',
            'ftp://testserver/workspace/shared/abc',
            '/elsewhere/workspace/shared/abc',
            '/workspace/shared/' + 'a' * 500,
        ]:
            form = self.get(page)
            assert 'message' not in form.initial, page
            assert 'subject' not in form.initial, page

    def test_no_prefill_without_topic(self):
        form = self.get('/workspace/shared/abc', topic=None)
        assert 'message' not in form.initial


class ContactFormTests(TestCase):
    def test_captcha_renders_once(self):
        response = self.client.get('/contact/', follow=True)
        assert response.status_code == 200
        assert response.content.decode().count('class="g-recaptcha') == 1


class AnnouncementBannerTests(TestCase):
    def test_homepage_shows_data_tools_banner(self):
        html = self.client.get('/').content.decode()
        assert 'aria-label="Announcement"' in html
        assert 'href="/tools/"' in html
        assert 'Learn more' in html
        assert 'class="navbar-link" href="/tools/"' in html
        assert 'sjvair-announcement-data-tools-2026-12' in html

    def test_other_pages_have_no_banner(self):
        html = self.client.get('/about/').content.decode()
        assert 'aria-label="Announcement"' not in html


@override_settings(
    EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend',
    SJVAIR_CONTACT_EMAILS=['contact@example.com'],
)
class ContactEmailTests(TestCase):
    def send(self, **overrides):
        data = {
            'name': 'Jane', 'email': 'jane@example.com', 'topic': 'Bug',
            'subject': 'Map is blank', 'message': 'Hello there',
        }
        data.update(overrides)
        form = ContactForm(data)
        with patch.object(ReCaptchaField, 'validate'):
            assert form.is_valid(), form.errors
        form.send_email()

    def test_recipients_reply_to_and_subject(self):
        self.send()
        message = mail.outbox[0]
        assert message.to == ['contact@example.com']
        assert message.reply_to == ['jane@example.com']
        assert message.subject == '[SJVAir - Bug] Map is blank'
        assert 'Hello there' in message.body
        assert message.alternatives

    def test_raw_html_and_quotes_stay_literal(self):
        self.send(message='<b>bold</b> it\'s "quoted" & more')
        message = mail.outbox[0]
        html = message.alternatives[0][0]
        assert '<b>bold</b>' not in html
        assert '&lt;b&gt;bold&lt;/b&gt;' in html
        assert '\\<b>bold\\</b> it\'s "quoted" & more' in message.body

    def test_contact_message_markdown_is_escaped(self):
        self.send(message='[click](http://evil.example) *hi*')
        message = mail.outbox[0]
        html = message.alternatives[0][0]
        assert '<a href="http://evil.example"' not in html
        assert '<em>' not in html
        assert '\\[click\\](http://evil.example) \\*hi\\*' in message.body

    def test_contact_message_autolink_is_escaped(self):
        self.send(message='see <https://evil.example> now')
        message = mail.outbox[0]
        html = message.alternatives[0][0]
        assert '<a href="https://evil.example"' not in html
        assert '\\<https://evil.example>' in message.body
