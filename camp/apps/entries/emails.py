from camp.utils.mail import MarkdownEmailMessage


class ExportReadyEmail(MarkdownEmailMessage):
    """context: url, monitor, start_date, end_date. Caller passes to=[email]."""
    subject = 'Your SJVAir data export for "{{ monitor.name }}" is ready'
    template_name = 'email/entry-export-download.md'
