from django import template
from django.utils.translation import get_language

from camp.apps.tutorials import manifest

register = template.Library()

# Each language's own name; deliberately not translated.
LANGUAGE_NAMES = {
    'en': 'English',
    'es': 'Español',
}


@register.inclusion_tag('tutorials/video.html')
def tutorial_video(video_id):
    video = manifest.video_for(video_id, get_language() or 'en')
    if video is None:
        return {'video': None}

    chosen = video['files'][video['language']]
    switch = []
    if len(video['files']) > 1:
        switch = [
            {
                'language': lang,
                'label': LANGUAGE_NAMES.get(lang, lang),
                'mp4': files['mp4'],
                'poster': files['poster'],
                'active': lang == video['language'],
            }
            for lang, files in sorted(video['files'].items(), key=lambda i: (i[0] != 'en', i[0]))
        ]
    return {'video': video, 'chosen': chosen, 'switch': switch}
