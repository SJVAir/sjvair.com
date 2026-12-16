from django.conf import settings

from camp.utils.mail import MarkdownEmailMessage


class BackfillFailedEmail(MarkdownEmailMessage):
    """context: job, job_label, management_command."""
    subject = '[SJVAir] {{ job_label }} failed'
    template_name = 'email/backfill-failed.md'

    def __init__(self, *args, to=None, from_email=None, **kwargs):
        super().__init__(
            *args,
            to=settings.ADMIN_EMAILS if to is None else to,
            from_email=settings.SERVER_EMAIL if from_email is None else from_email,
            **kwargs,
        )
