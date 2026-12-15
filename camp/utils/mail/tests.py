import io
import tempfile
from pathlib import Path

from django.core import mail
from django.core.management import call_command
from django.urls import reverse
from django.test import TestCase, override_settings

from camp.apps.contact.management.commands.preview_email import SAMPLES
from camp.utils.mail import MarkdownEmailMessage, TemplatedEmailMessage
from camp.utils.mail.text import escape_markdown


class Greeting(MarkdownEmailMessage):
    subject = 'Export for {{ name }}'
    template_name = 'email/tests/greeting.md'


class GreetingWithDefault(Greeting):
    to = ['default@example.com']


class PlainGreeting(TemplatedEmailMessage):
    subject = 'Plain'
    body = 'Hi {{ name }}'


@override_settings(
    EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend',
    DOMAIN='https://www.example.org',
)
class MarkdownEmailMessageTests(TestCase):
    def html(self, message):
        alternatives = message.alternatives
        assert len(alternatives) == 1
        content, mimetype = alternatives[0]
        assert mimetype == 'text/html'
        return content

    def test_plain_text_is_the_markdown(self):
        message = Greeting(context={'name': 'Joe'})
        assert '**Hello** Joe' in message.body

    def test_html_part_uses_the_layout(self):
        html = self.html(Greeting(context={'name': 'Joe'}))
        assert '>Hello</strong>' in html
        assert html.startswith('<!doctype html>')
        assert '>SJVAir.com</a>' in html

    def test_footer_has_social_links(self):
        html = self.html(Greeting(context={'name': 'Joe'}))
        for url in (
            'https://bsky.app/profile/sjvair.com',
            'https://www.facebook.com/sjvair',
            'https://www.instagram.com/sjvair_quality',
        ):
            assert f'href="{url}"' in html

    def test_styles_are_inlined(self):
        html = self.html(Greeting(context={'name': 'Joe'}))
        assert 'class="card"' in html
        card = html[html.index('class="card"'):].split('>', 1)[0]
        assert 'style=' in card
        link = html[html.index('href="http://example.com"'):].split('>', 1)[0]
        assert 'style=' in link or 'style=' in html[html.rindex('<a', 0, html.index('href="http://example.com"')):html.index('href="http://example.com"')]
        assert '@media' in html
        assert '<style' in html

    def test_logo_url_is_absolute(self):
        with override_settings(STATIC_URL='/static/'):
            html = self.html(Greeting(context={'name': 'Joe'}))
            assert 'src="https://www.example.org/static/img/sjvair.png"' in html
        with override_settings(STATIC_URL='https://cdn.example.com/static/'):
            html = self.html(Greeting(context={'name': 'Joe'}))
            assert 'src="https://cdn.example.com/static/img/sjvair.png"' in html
        with override_settings(STATIC_URL='//cdn.example.com/static/'):
            html = self.html(Greeting(context={'name': 'Joe'}))
            assert 'src="https://cdn.example.com/static/img/sjvair.png"' in html

    @override_settings(DOMAIN='https://www.sjvair.com')
    def test_footer_links_are_absolute(self):
        html = self.html(Greeting(context={'name': 'Joe'}))
        assert 'href="https://www.sjvair.com/"' in html
        assert 'href="https://www.sjvair.com/contact/"' in html

    def test_unfiltered_context_is_verbatim_in_text_and_escaped_in_html(self):
        value = 'Joe\'s "Yard" & <b>x</b>'
        message = Greeting(context={'name': 'Joe', 'raw': value})
        assert value in message.body
        html = self.html(message)
        assert '<b>x</b>' not in html
        assert '&lt;b&gt;x&lt;/b&gt;' in html

    def test_rendering_logs_nothing_from_cssutils(self):
        with self.assertNoLogs('CSSUTILS'):
            Greeting(context={'name': 'Joe'})

    def test_explicit_empty_to_beats_the_class_default(self):
        message = GreetingWithDefault(context={'name': 'Joe'}, to=[])
        assert message.to == []
        assert message.send() == 0
        assert len(mail.outbox) == 0

    def test_contact_url_name_resolves(self):
        assert reverse('contact:form') == '/contact/'

    def test_subject_is_not_html_escaped(self):
        message = Greeting(context={'name': 'Joe\'s "Yard"'})
        assert message.subject == 'Export for Joe\'s "Yard"'

    def test_no_recipients_sends_nothing(self):
        assert Greeting(context={'name': 'Joe'}, to=[]).send() == 0
        assert PlainGreeting(context={'name': 'Joe'}, to=[]).send() == 0
        assert len(mail.outbox) == 0

    def test_sends_to_default_recipients(self):
        assert GreetingWithDefault(context={'name': 'Joe'}).send() == 1
        assert mail.outbox[0].to == ['default@example.com']

    def test_email_block_html_and_text(self):
        message = Greeting(context={'name': 'Joe'})
        html = self.html(message)
        assert 'HTMLBOX Box' in html
        assert 'TEXTBOX' not in html
        assert 'TEXTBOX Box' in message.body
        assert 'HTMLBOX' not in message.body
        assert 'email-block' not in html
        assert 'email-block' not in message.body

    def test_typed_marker_is_not_a_block(self):
        message = Greeting(context={'name': '[[email-block:abc:0]]'})
        html = self.html(message)
        assert 'email-block:abc:0' in message.body
        assert 'email-block:abc:0' in html

    def test_escape_markdown(self):
        assert escape_markdown('[x](http://e) *b* _i_ `c` !') == '\\[x\\](http://e) \\*b\\* \\_i\\_ \\`c\\` \\!'

    def test_md_escape_keeps_user_text_inert(self):
        message = Greeting(context={'name': '[click](http://evil) *b*'})
        html = self.html(message)
        assert 'href="http://evil"' not in html
        assert '[click](http://evil)' in html

    def test_schedule_sends(self):
        Greeting.schedule(context={'name': 'Joe'}, to=['a@example.com'])
        assert len(mail.outbox) == 1
        assert mail.outbox[0].to == ['a@example.com']


@override_settings(DOMAIN='')
class PreviewEmailTests(TestCase):
    def test_writes_every_sample(self):
        assert SAMPLES
        with tempfile.TemporaryDirectory() as tmp:
            call_command('preview_email', output_dir=tmp, stdout=io.StringIO())
            for name in SAMPLES:
                assert (Path(tmp) / f'email-preview-{name}.html').read_text().startswith('<!doctype html>')
                assert (Path(tmp) / f'email-preview-{name}.txt').read_text()

    def test_preview_links_are_absolute(self):
        with tempfile.TemporaryDirectory() as tmp:
            call_command('preview_email', output_dir=tmp, stdout=io.StringIO())
            html = (Path(tmp) / 'email-preview-layout.html').read_text()
        assert 'href="http://localhost:8000/"' in html
        assert 'href="http://localhost:8000/contact/"' in html
        assert 'src="http://localhost:8000/static/img/sjvair.png"' in html
        assert 'href="/' not in html
