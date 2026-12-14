from django.conf import settings

from camp.utils.mail import MarkdownEmailMessage


class EarthdataTokenExpiryEmail(MarkdownEmailMessage):
    """context: days_left."""
    subject = 'TEMPO Earthdata token expires in {{ days_left }} day{{ days_left|pluralize }}'
    template_name = 'email/earthdata-token-expiry.md'

    def __init__(self, *args, to=None, from_email=None, **kwargs):
        super().__init__(
            *args,
            to=settings.TEMPO_ALERT_EMAILS if to is None else to,
            from_email=settings.SERVER_EMAIL if from_email is None else from_email,
            **kwargs,
        )
