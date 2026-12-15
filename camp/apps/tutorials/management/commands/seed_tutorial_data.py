from datetime import timedelta

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from camp.apps.monitors.models import LatestEntry

User = get_user_model()


class Command(BaseCommand):
    help = (
        'Local development only: reset the tutorial account (deleting it so the '
        'signup can be filmed from scratch) and check there are monitors with recent data.'
    )

    def add_arguments(self, parser):
        parser.add_argument('--phone', default='+15595550100', help='The tutorial account phone number.')

    def handle(self, *args, **options):
        if not settings.DEBUG:
            raise CommandError('seed_tutorial_data only runs with DEBUG on (local development).')

        deleted, _ = User.objects.filter(phone=options["phone"]).delete()
        self.stdout.write('deleted tutorial account' if deleted else 'no tutorial account')

        cutoff = timezone.now() - timedelta(hours=2)
        recent = (
            LatestEntry.objects
            .filter(timestamp__gte=cutoff, monitor__is_hidden=False)
            .values('monitor').distinct().count()
        )
        self.stdout.write(f'{recent} monitors with recent data')
        if not recent:
            self.stdout.write('warning: no monitors with recent data; start ingestion before filming')
