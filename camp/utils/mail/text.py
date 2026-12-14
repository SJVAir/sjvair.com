import re

# What makes links ([text](url)), images (![...]) and emphasis or code in
# Markdown. Escaping only these keeps ordinary names and messages readable
# in the plain-text part, which is the Markdown source. < starts an autolink (<https://...>) and raw HTML; > alone is harmless.
_MARKDOWN_SPECIAL = re.compile(r'([\\`*_\[\]!<])')


def escape_markdown(value):
    """User-written text (a name, a message) put into a Markdown email,
    backslash-escaped so it reads as itself: someone signing up as
    "[Click here](https://...)" mustn't put a link in our email."""
    return _MARKDOWN_SPECIAL.sub(r'\\\1', str(value or ''))
