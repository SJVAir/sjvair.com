from django.conf import settings

from camp.utils.mail import MarkdownEmailMessage


class ContactEmail(MarkdownEmailMessage):
    """context: the contact form's cleaned_data. Caller passes reply_to=[sender]."""
    subject = '[SJVAir - {{ topic }}] {{ subject }}'
    template_name = 'email/contact-form.md'

    def __init__(self, *args, to=None, **kwargs):
        # Read at construction so settings overrides apply.
        super().__init__(*args, to=settings.SJVAIR_CONTACT_EMAILS if to is None else to, **kwargs)
