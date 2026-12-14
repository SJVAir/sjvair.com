from django_huey import db_task


@db_task(retries=3, retry_delay=60)
def send_email_message(EmailMessage, context=None, to=None, from_email=None, reply_to=None, **kwargs):
    """Build (and thereby render) the message inside the task, so the
    Markdown and CSS-inlining work runs off the request cycle, then send it.
    A retry redoes the cheap, deterministic rendering too; only the send can
    actually fail."""
    message = EmailMessage(context=context, to=to, from_email=from_email, reply_to=reply_to, **kwargs)
    message.send()
