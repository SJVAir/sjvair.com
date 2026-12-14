'''
Filming mode: lets a scripted browser film the SMS-alerts signup locally
without sending real texts. Imported by settings, so this module must not
import anything that needs configured Django settings.
'''


def check_tutorial_mode(enabled, debug, deployed=False):
    if enabled and (not debug or deployed):
        from django.core.exceptions import ImproperlyConfigured
        raise ImproperlyConfigured('TUTORIAL_MODE requires DEBUG and a local host; it is for local filming only.')


def tutorial_mode_active():
    import os
    from django.conf import settings
    return bool(settings.TUTORIAL_MODE and settings.DEBUG and not os.environ.get('DYNO'))
