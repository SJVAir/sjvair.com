import functools

from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.http import HttpResponse
from django.urls import include, path, re_path

from redis.asyncio import Redis as RedisClient

from health_check.checks import Cache, Database, Storage
from health_check.contrib.psutil import Memory
from health_check.contrib.redis import Redis
from health_check.views import HealthCheckView

from camp.apps.accounts.views import TwilioInboundSMS
from camp.apps.alerts.views import TwilioStatusCallback
from camp.apps.calheatscore.health_checks import CalHeatScoreHealthCheck
from camp.apps.emissions.health_checks import (
    CarbonMapperHealthCheck,
    ICISAirHealthCheck,
    WellSTARHealthCheck,
)
from camp.apps.forecasts.health_checks import ForecastsHealthCheck
from camp.apps.pesticides.health_checks import SprayDaysHealthCheck
from camp.apps.tempo.health_checks import TempoHealthCheck
from camp.apps.monitors.health_checks import (
    AirGradientHealthCheck,
    AirNowHealthCheck,
    AQLiteHealthCheck,
    AQviewHealthCheck,
    CCACBAMHealthCheck,
    CIMISHealthCheck,
    PurpleAirHealthCheck,
    VOZBoxHealthCheck,
)
from camp.utils import views

admin.site.site_title = "SJVAir Admin"
admin.site.site_header = "SJVAir Admin"

# Keeps honest crawlers off the explorers' filtered pages (see camp.utils.loadshed).
ROBOTS_TXT = '''User-agent: *
Disallow: /tools/*?
'''

urlpatterns = [
    path('robots.txt', lambda request: HttpResponse(ROBOTS_TXT, content_type='text/plain'), name='robots-txt'),
    path('api/', include('camp.api.urls', namespace='api')),
    path('account/', include(('camp.apps.accounts.urls', 'account'), namespace='account')),
    path('contact/', include(('camp.apps.contact.urls', 'contact'), namespace='contact')),
    path('support/', include(('camp.apps.helpdesk.urls', 'helpdesk'), namespace='helpdesk')),
    path('tools/', views.DataTools.as_view(), name='tools'),
    path('tools/pesticides/', include(('camp.apps.pesticides.urls', 'pesticides'), namespace='pesticides')),
    path('tools/emissions/', include(('camp.apps.emissions.urls', 'emissions'), namespace='emissions')),
    path('app/', views.GetTheApp.as_view(), name='app'),

    # The data dashboard (SJVAir/data-dashboard), embedded like monitor-map
    path('', include('camp.apps.workspace.urls')),

    # @sjvair/monitor-map specific routes
    path('guidelines/', views.GuidelinesPage.as_view(template_name='pages/guidelines/index.html'), name='guidelines'),
    path('guidelines/schools/', views.GuidelinesPage.as_view(template_name='pages/guidelines/schools.html'), name='guidelines-schools'),
    path('monitor/<monitor_id>/', views.PageTemplate.as_view(template_name='pages/index.html')),
    path('widget/', views.RenderStatic.as_view(static_file='widget/index.html')),

    path('prose/', include('prose.urls')),

    path('webhooks/twilio/status/', TwilioStatusCallback.as_view(), name='twilio-status-callback'),
    path('webhooks/twilio/inbound/', TwilioInboundSMS.as_view(), name='twilio-inbound-sms'),

    # Admin-y stuff
    path('admin/', include('admin_honeypot.urls', namespace='admin_honeypot')),
    path('batcave/stats.json', views.AdminStats.as_view(), name='admin-stats'),
    path('batcave/flush-queue/<str:key>/', views.FlushQueue.as_view(), name='flush-queue'),

    path('batcave/reports/', include(('camp.apps.reports.urls', 'reports'), namespace='reports')),
    path('batcave/', admin.site.urls),
]

urlpatterns += [path('system-status/', include(([
    path('', HealthCheckView.as_view(
        checks=[
            Database,
            Cache,
            Storage,
            Memory,
            # One check per huey queue: each has its own Redis database. A lambda,
            # not a partial, so the URL (and its password) never shows in a repr.
            *[
                functools.partial(Redis, client_factory=lambda url=url: RedisClient.from_url(url))
                for url in settings.HUEY_REDIS_URLS.values() if url
            ],
        ],
        extra_context={'title': 'Infrastructure'},
    ), name='index'),

    path('data-feeds/', HealthCheckView.as_view(
        checks=[
            AirGradientHealthCheck,
            AirNowHealthCheck,
            AQLiteHealthCheck,
            AQviewHealthCheck,
            CCACBAMHealthCheck,
            CIMISHealthCheck,
            PurpleAirHealthCheck,
            VOZBoxHealthCheck,
            CalHeatScoreHealthCheck,
            ForecastsHealthCheck,
            WellSTARHealthCheck,
            SprayDaysHealthCheck,
            ICISAirHealthCheck,
            CarbonMapperHealthCheck,
            TempoHealthCheck,
        ],
        extra_context={'title': 'Data Feeds'},
    ), name='data-feeds'),
], 'system-status')))]

if settings.DEBUG:
    import debug_toolbar
    urlpatterns += [path('__debug__/', include(debug_toolbar.urls))]
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)

# Catch-all to render templates based on the path
urlpatterns += [re_path('^', views.PageTemplate.as_view())]
