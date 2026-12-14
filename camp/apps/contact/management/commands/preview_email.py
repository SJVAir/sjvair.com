from datetime import date
from pathlib import Path
from types import SimpleNamespace

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.test import override_settings

from camp.apps.contact.emails import ContactEmail
from camp.apps.entries.emails import ExportReadyEmail
from camp.apps.monitors.emails import BackfillFailedEmail
from camp.apps.tempo.emails import EarthdataTokenExpiryEmail
from camp.utils.mail import MarkdownEmailMessage


class LayoutPreviewEmail(MarkdownEmailMessage):
    """Exercises everything the layout styles."""
    subject = 'Email layout preview'
    template_name = 'email/preview-layout.md'


def _monitor():
    return SimpleNamespace(
        name='Joe\'s "Yard"', get_device=lambda: 'PurpleAir PA-II',
        get_absolute_url=lambda: '/monitor/abc123',
    )


def _job():
    return SimpleNamespace(
        consecutive_failures=5, state='failed', cursor=date(2024, 3, 1),
        range_start=date(2024, 1, 1), range_end=date(2024, 6, 1),
        last_error='Stalled: no progress for 2 hours',
    )


# name -> factory building the real email message with representative sample
# context, so the preview goes through the exact pipeline a real send does.
SAMPLES = {
    'export-ready': lambda: ExportReadyEmail(context={
        'url': 'https://example.com/exports/yard.csv', 'monitor': _monitor(),
        'start_date': date(2025, 1, 1), 'end_date': date(2025, 1, 31),
    }, to=['preview@example.com']),
    'contact': lambda: ContactEmail(context={
        'name': 'Jane *Doe*', 'email': 'jane@example.com', 'topic': 'Bug',
        'subject': 'Map is blank',
        'message': 'Hello,\n\nSee [this link](http://evil.example) and *this*.\n\nThanks',
    }, reply_to=['jane@example.com'], to=['preview@example.com']),
    'earthdata-token-expiry': lambda: EarthdataTokenExpiryEmail(
        context={'days_left': 5}, to=['preview@example.com']),
    'backfill-failed': lambda: BackfillFailedEmail(context={
        'job': _job(), 'job_label': 'Legacy entry backfill',
        'management_command': 'python manage.py backfill_legacy_entries',
    }, to=['preview@example.com']),
    'layout': lambda: LayoutPreviewEmail(context={}, to=['preview@example.com']),
}


class Command(BaseCommand):
    help = (
        'Render the sample emails through the real send pipeline to '
        'email-preview-<name>.html and .txt files you can open in a browser.'
    )

    def add_arguments(self, parser):
        parser.add_argument(
            '--output-dir', default=str(Path(settings.BASE_DIR) / 'tmp' / 'emails'),
            help='Directory to write the files into (default: tmp/emails).',
        )
        parser.add_argument(
            '--base-url', default='http://localhost:8000',
            help='Where the dev server is reachable from your browser; used to '
                 'absolutize relative static URLs (default: http://localhost:8000).',
        )

    def handle(self, *args, **options):
        output_dir = Path(options['output_dir'])
        output_dir.mkdir(parents=True, exist_ok=True)
        base_url = options['base_url'].rstrip('/')

        # Emails always carry absolute links; DOMAIN is empty in local dev, so
        # point it at the dev server for the render.
        with override_settings(DOMAIN=base_url):
            for name, build in sorted(SAMPLES.items()):
                message = build()
                html = next((content for content, mimetype in message.alternatives if mimetype == 'text/html'), None)
                if html is None:
                    raise CommandError(f'{name!r} produced no text/html alternative.')

                html_path = output_dir / f'email-preview-{name}.html'
                html_path.write_text(html, encoding='utf-8')
                text_path = output_dir / f'email-preview-{name}.txt'
                text_path.write_text(message.body, encoding='utf-8')
                self.stdout.write(self.style.SUCCESS(f'{html_path}  ({message.subject})'))
                self.stdout.write(f'{text_path}')
