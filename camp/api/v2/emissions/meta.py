from django.conf import settings
from resticus import generics, http

from camp.apps.emissions import links, methane


class EmissionsMeta(generics.Endpoint):
    """
    What a client needs to draw the emissions data. Only `methane` (Carbon
    Mapper's sources) so far. Keys are permanent; labels may change.

    `groups`: the sector groups in display order, each `{key, label, color,
    order}`; `key` is a feature's `group`. `attribution`: the credit every
    rendering must carry (Carbon Mapper's terms). `recent`: the window
    `methane/recent/` covers, in months and in words. `links`: the explorer's
    Methane pages as absolute URLs on the request's origin: `source_area`
    (the sources within a mile of a point, with every plume) and
    `methane_page` (the whole Valley). `link_params` (same keys) lists the
    query params a client may add, each `{param, from}`: append
    `&param=value` (`?` when the link has no query), URL-encoded, for each
    entry whose `from` value the client has. The `from` values: `lat` and
    `lng` (the feature's point; `source_area` needs both) and `group`.
    """

    def get(self, request):
        response = http.Http200({'data': {'methane': {
            'groups': [
                {'key': value.value, 'label': label, 'color': color, 'order': order}
                for order, (value, label, color) in enumerate(methane.GROUPS, start=1)
            ],
            'attribution': methane.attribution(),
            'recent': {'months': settings.METHANE_RECENT_MONTHS, 'label': methane.recent_label()},
            'links': links.explorer_links(request),
            'link_params': links.LINK_PARAMS,
        }}})
        response['Cache-Control'] = 'public, max-age=3600'
        return response
