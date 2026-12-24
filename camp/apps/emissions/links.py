"""
Links into the emissions explorer's Methane pages, served by `emissions/meta/`
in the shape of `pesticides/meta/`'s (camp.apps.pesticides.links): a page's
absolute URL, and the query params a client may add to it.
"""
from django.urls import reverse

# Which client values fill which query params of each link (see EmissionsMeta).
LINK_PARAMS = {
    'source_area': [{'param': 'lat', 'from': 'lat'}, {'param': 'lng', 'from': 'lng'}],
    'methane_page': [{'param': 'sector', 'from': 'group'}],
}


def explorer_links(request):
    """The Methane pages as absolute URLs on the request's origin."""
    return {
        'source_area': request.build_absolute_uri(reverse('emissions:near-me-methane') + '?radius=1'),
        'methane_page': request.build_absolute_uri(reverse('emissions:methane')),
    }
