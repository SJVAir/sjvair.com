from django.conf import settings
from django.http import Http404
from django.utils import timezone

from camp.utils import loadshed
from camp.utils.beta import beta_tools_enabled, is_beta_path


class ExplorerLoadShedMiddleware:
    """
    Turns explorer pages (/tools/) away with a quick 503 once they have waited
    too long in the router's queue, before any other middleware or the view
    runs, so a crawler can't back up the API and the rest of the site behind
    them. Filtered explorer pages (with a query string) are sent noindex. See
    camp.utils.loadshed.
    """
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if not request.path.startswith(loadshed.PREFIX):
            return self.get_response(request)
        if loadshed.should_shed(request):
            return loadshed.shed_response()
        response = self.get_response(request)
        if request.META.get('QUERY_STRING'):
            response.setdefault('X-Robots-Tag', 'noindex')
        return response


class TimezoneMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        timezone.activate(settings.DEFAULT_TIMEZONE)
        return self.get_response(request)

class BetaToolsMiddleware:
    """The beta pages (/tools/ but the public explorers, /workspace) are a 404 for anyone without the flag (see utils.beta)."""
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if is_beta_path(request.path) and not beta_tools_enabled(request):
            raise Http404()
        return self.get_response(request)
