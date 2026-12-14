import logging

import requests

from django.conf import settings
from django.core.cache import cache

logger = logging.getLogger(__name__)

CACHE_KEY = 'tutorials:manifest'
CACHE_OK = 3600
CACHE_FAIL = 300


def get_manifest():
    '''
    The published tutorials manifest, or {} when there is none. A good answer
    is cached an hour; a failure (or no usable answer) is cached five minutes
    so a broken manifest is not refetched on every page view.
    '''
    url = settings.TUTORIALS_MANIFEST_URL
    if not url:
        return {}

    manifest = cache.get(CACHE_KEY)
    if manifest is not None:
        return manifest

    try:
        response = requests.get(url, timeout=5)
        response.raise_for_status()
        data = response.json()
        if not isinstance(data, dict) or not isinstance(data.get('videos'), dict):
            raise ValueError('manifest has no videos dict')
    except Exception as err:
        logger.warning('Could not load the tutorials manifest: %s', err)
        cache.set(CACHE_KEY, {}, timeout=CACHE_FAIL)
        return {}

    cache.set(CACHE_KEY, data, timeout=CACHE_OK)
    return data


def _usable(files):
    usable = {}
    if not isinstance(files, dict):
        return usable
    for lang, entry in files.items():
        if not isinstance(entry, dict):
            continue
        mp4 = entry.get('mp4')
        if not isinstance(mp4, str) or not mp4.startswith(('https://', 'http://')):
            continue
        poster = entry.get('poster')
        if not isinstance(poster, str) or not poster.startswith(('https://', 'http://')):
            poster = ''
        usable[lang] = {'mp4': mp4, 'poster': poster}
    return usable


def video_for(video_id, language):
    video = get_manifest().get('videos', {}).get(video_id)
    if not isinstance(video, dict):
        return None

    files = _usable(video.get('files'))
    language = language or ''
    if language not in files:
        language = language.split('-')[0]
    if language not in files:
        language = 'en'
    if language not in files:
        return None

    titles = video.get('title')
    titles = titles if isinstance(titles, dict) else {}
    title = titles.get(language) or titles.get('en') or ''

    return {
        'id': video_id,
        'language': language,
        'title': title,
        'shape': video.get('shape') if video.get('shape') in ('portrait', 'landscape') else 'landscape',
        'files': files,
    }
