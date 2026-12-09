from django.conf import settings
from urllib.parse import urlencode

from django.http import Http404, HttpResponse, HttpResponseRedirect
from django.utils import timezone

from camp.utils import loadshed
from camp.utils.beta import (
    TOOLS_LANDING_PATH, beta_tools_enabled, explorer_login_required, is_beta_path, is_login_path,
)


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


class ExplorerLoginMiddleware:
    """
    Pages under /tools/ (all but the landing page itself, see utils.beta) send
    a signed-out visitor to the /tools/ landing page, with `next` holding the
    page they asked for so sign-up and login bring them back to it. An htmx
    request (the explorers boost their links and swap #explorer-body) gets an
    HX-Redirect instead, so the browser navigates rather than swapping the
    landing page into the explorer.
    """
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if is_login_path(request.path) and explorer_login_required(request):
            url = f'{TOOLS_LANDING_PATH}?{urlencode({"next": request.get_full_path()}, safe="/")}'
            if request.headers.get('HX-Request') == 'true':
                response = HttpResponse(status=200)
                response['HX-Redirect'] = url
            else:
                response = HttpResponseRedirect(url)
            response['Cache-Control'] = 'no-store'
            return response
        return self.get_response(request)
