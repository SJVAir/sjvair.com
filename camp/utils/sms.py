import json
import re
import unicodedata
import uuid
from contextlib import contextmanager
from pathlib import Path
from random import choice
from types import SimpleNamespace

from django.conf import settings
from django.utils import timezone, translation
from django.utils.module_loading import import_string

import twilio.rest

SMS_CHAR_MAP = str.maketrans({
    '‘': "'", '’': "'", '“': '"', '”': '"',
    '–': '-', '—': '-', '…': '...',
    '\u00bf': '?', '\u00a1': '!',
})


# ASCII printables that are not in the GSM-7 basic set (extension table or absent).
NOT_GSM_7_BASIC = set('[]{}\\^~|`')


def gsm_fold(text):
    '''
    Fold text to plain ASCII that is safe in a GSM-7 SMS: accents are
    stripped, curly quotes and dashes flattened, and anything else dropped.
    Newlines are kept.
    '''
    text = unicodedata.normalize('NFKD', text.translate(SMS_CHAR_MAP))
    return ''.join(
        char for char in text
        if char == '\n' or (ord(char) < 128 and char.isprintable() and char not in NOT_GSM_7_BASIC)
    )


def sms_safe(text, max_length=60):
    '''
    Reduce owner-set text to plain ASCII so one stray character (accent,
    curly quote, emoji) can't force UCS-2 and double the billed segments.
    '''
    text = re.sub(r'\s+', ' ', gsm_fold(text)).strip()
    if len(text) > max_length:
        text = text[:max_length - 3].rstrip() + '...'
    return text


def sms_language(language=None):
    '''
    The language code to render an SMS in: the user's preferred language
    (a variant such as es-mx resolves to a supported one), or
    settings.LANGUAGE_CODE when it is blank or not one we offer.
    '''
    if language:
        try:
            return translation.get_supported_language_variant(language)
        except LookupError:
            pass
    return settings.LANGUAGE_CODE


@contextmanager
def sms_translation(language=None):
    '''Activate the recipient's language while an SMS body is rendered.'''
    with translation.override(sms_language(language)):
        yield


# Backends (like Django's EMAIL_BACKEND): settings.SMS_BACKEND names one.

def send_sms(to, body, **kwargs):
    '''
    Send a text through the backend named by settings.SMS_BACKEND. Extra
    kwargs (e.g. status_callback) go to the backend. Backend errors propagate.
    '''
    backend = import_string(settings.SMS_BACKEND)()
    return backend.send(to, body, **kwargs)


class TwilioBackend:
    def send(self, to, body, **kwargs):
        client = twilio.rest.Client(
            settings.TWILIO_ACCOUNT_SID,
            settings.TWILIO_AUTH_TOKEN
        )
        return client.messages.create(
            to=str(to),
            from_=choice(settings.TWILIO_PHONE_NUMBERS),
            body=body,
            **kwargs,
        )


class CapturingBackend:
    '''Base for backends that capture a message instead of sending it.'''

    def send(self, to, body, **kwargs):
        sent_at = timezone.now()
        record = {
            'to': str(to),
            'body': body,
            'sent_at': sent_at.isoformat(),
            'kwargs': kwargs,
        }
        self.store(record, sent_at)
        return SimpleNamespace(sid='SMfile' + uuid.uuid4().hex, status='sent')

    def store(self, record, sent_at):
        raise NotImplementedError


class FileBackend(CapturingBackend):
    '''One JSON file per message in settings.SMS_FILE_PATH, oldest first by name.'''

    def store(self, record, sent_at):
        directory = Path(settings.SMS_FILE_PATH)
        directory.mkdir(parents=True, exist_ok=True)
        name = f'{sent_at:%Y%m%dT%H%M%S%f}-{record["to"][-4:]}.json'
        (directory / name).write_text(json.dumps(record, default=str, indent=2))


outbox = []


class LocmemBackend(CapturingBackend):
    '''Appends each message to the module-level `outbox` list.'''

    def store(self, record, sent_at):
        outbox.append(record)
