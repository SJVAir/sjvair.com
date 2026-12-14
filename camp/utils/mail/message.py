import logging
import re
import secrets

from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.template import Context, Template
from django.template.loader import get_template, render_to_string
from django.utils.safestring import mark_safe

from markdown_it import MarkdownIt
from premailer import transform

from camp.utils.mail.tasks import send_email_message


class TemplatedEmailMessage(EmailMultiAlternatives):
    """An email whose subject and body come from templates and context.

    Subclasses set ``subject`` (a template string), ``template_name`` (the
    body template), and optionally ``to`` / ``from_email`` / ``reply_to``.
    Context is kept on the instance as ``self.context``, so it must be
    picklable whenever it needs to cross into a task (see ``schedule()``).
    """

    subject = ''
    body = None
    to = None
    from_email = None
    reply_to = None
    template_name = None
    default_context = None

    def __init__(self, context=None, to=None, from_email=None, reply_to=None, **kwargs):
        self.context = self.get_context(**(context or {}))
        super().__init__(
            subject=self.render_subject(),
            body=self.render_body(),
            to=to if to is not None else self.to,
            from_email=from_email if from_email is not None else self.from_email,
            reply_to=reply_to if reply_to is not None else self.reply_to,
            **kwargs,
        )
        for content, mimetype in self.get_alternatives():
            self.attach_alternative(content, mimetype)

    def send(self, fail_silently=False):
        if not self.recipients():
            # Nobody to send to: don't open a connection.
            return 0
        return super().send(fail_silently=fail_silently)

    @classmethod
    def schedule(cls, context=None, to=None, from_email=None, reply_to=None, **kwargs):
        """Queue construction (rendering) and delivery on a Huey task.
        `context` crosses into Redis unrendered, so it must be picklable."""
        send_email_message(cls, context, to, from_email, reply_to, **kwargs)

    def get_context(self, **kwargs):
        context = {}
        if self.default_context is not None:
            context.update(self.default_context)
        context.update(kwargs)
        return context

    def get_template_name(self):
        return self.template_name

    def get_alternatives(self):
        return []

    def render_subject(self):
        # autoescape off: the subject is a plain-text header, not HTML.
        return Template(self.subject).render(Context(self.context, autoescape=False))

    def render_body(self):
        template_name = self.get_template_name()
        if template_name is not None:
            return render_to_string(template_name, self.context)

        if self.body is not None:
            return Template(self.body).render(Context(self.context, autoescape=False))


class EmailBlocks:
    """What {% email_block %} rendered for one message. Each block leaves a
    marker in the Markdown source, on a line of its own, that is swapped for
    the block afterwards. The marker carries a per-message key, so the same
    text typed by a user never pulls a block in."""

    def __init__(self):
        self.key = secrets.token_hex(8)
        self.blocks = []
        self.marker = re.compile(rf'\[\[email-block:{self.key}:(\d+)\]\]')

    def add(self, html, text):
        self.blocks.append({'html': html, 'text': text})
        return f'[[email-block:{self.key}:{len(self.blocks) - 1}]]'

    def sub(self, kind, source):
        return self.marker.sub(lambda m: self.blocks[int(m[1])][kind], source)


class MarkdownEmailMessage(TemplatedEmailMessage):
    """Render template_name as Markdown for the plain-text body and attach
    the HTML rendering of the same source, in the branded layout, as an
    alternative.

    Raw HTML in the source is escaped (it carries user text). For layout
    Markdown can't do, templates use {% email_block %}: a trusted template
    rendered twice, as HTML for the HTML part and as text for the plain-text
    body, dropped in where the tag was."""

    layout_template = 'email/base.html'

    def get_context(self, **kwargs):
        context = super().get_context(**kwargs)
        # Filled by {% email_block %} while the body renders.
        context['email_blocks'] = EmailBlocks()
        return context

    def render_body(self):
        self.markdown_source = self.render_markdown_source()
        return self.context['email_blocks'].sub('text', self.markdown_source)

    def render_markdown_source(self):
        # Autoescape off: the source is Markdown, not HTML, and the plain-text
        # part is that source verbatim (no &quot; entities). The HTML part
        # stays safe because the renderer has html off and base.html and the
        # block partials render separately with autoescape on.
        template_name = self.get_template_name()
        if template_name is not None:
            return get_template(template_name).template.render(Context(self.context, autoescape=False))
        return super().render_body()

    def get_alternatives(self):
        # breaks=True so newlines in the source render as <br>.
        fragment = MarkdownIt('commonmark', {'breaks': True, 'html': False}).render(self.markdown_source)
        # Each block marker is its own paragraph; the block replaces it whole.
        blocks = self.context['email_blocks']
        fragment = re.sub(rf'<p>(\[\[email-block:{blocks.key}:\d+\]\])</p>', r'\1', fragment)
        fragment = blocks.sub('html', fragment)

        html = render_to_string(self.layout_template, {
            'content': mark_safe(fragment),
            'social_links': settings.SOCIAL_LINKS,
            'subject': self.subject,
        })

        # strip_important=False keeps the !important on the responsive @media
        # rules premailer leaves in the <style> block; without it they can't
        # override the inlined desktop styles on mobile.
        # disable_basic_attributes stops premailer rewriting the logo's
        # numeric width/height attrs (needed by Outlook) into width="auto".
        inlined = transform(
            html,
            strip_important=False,
            disable_basic_attributes=['width', 'height'],
            cssutils_logging_level=logging.CRITICAL,
        )
        # premailer drops the doctype; without it clients render in quirks mode.
        if not inlined.lstrip().lower().startswith('<!doctype'):
            inlined = f'<!doctype html>\n{inlined}'
        return [(inlined, 'text/html')]
