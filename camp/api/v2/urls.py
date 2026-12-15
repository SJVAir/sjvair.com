from django.urls import include, path

from resticus.views import DocsView, OpenAPISchemaView

from . import endpoints
from .alerts.endpoints import SubscriptionList

app_name = 'api'

urlpatterns = [
    path('openapi.json', OpenAPISchemaView.as_view(
        title='SJVAir API',
        version='2.0',
        description='Air quality monitoring data for the San Joaquin Valley.',
        urlconf='camp.api.v2.urls',
    ), name='openapi-schema'),

    path('docs/', DocsView.as_view(
        ui='scalar',
        schema_url='/api/2.0/openapi.json',
        title='SJVAir API Docs',
    ), name='api-docs'),

    path('time/', endpoints.CurrentTime.as_view(), name='current-time'),
    path('alerts/subscriptions/', SubscriptionList.as_view(), name='subscription-list'),

    path('account/', include('camp.api.v2.accounts.urls', namespace='account')),
    path('monitors/', include('camp.api.v2.monitors.urls', namespace='monitors')),
    path('meta/', include('camp.api.v2.meta.urls', namespace='meta')),
    path('calibrations/', include('camp.api.v2.calibrations.urls', namespace='calibrations')),
    path('calenviroscreen/', include('camp.api.v2.ces.urls', namespace='ces')),
    path('hpi/', include('camp.api.v2.hpi.urls', namespace='hpi')),
    path('calheatscore/', include('camp.api.v2.calheatscore.urls', namespace='calheatscore')),
    path('regions/', include('camp.api.v2.regions.urls', namespace='regions')),
    path('emissions/', include('camp.api.v2.emissions.urls', namespace='emissions')),
    path('forecasts/', include('camp.api.v2.forecasts.urls', namespace='forecasts')),
    path('hms/', include('camp.api.v2.hms.urls', namespace='hms')),
    path('tempo/', include('camp.api.v2.tempo.urls', namespace='tempo')),
    path('pesticides/', include('camp.api.v2.pesticides.urls', namespace='pesticides')),
    path('documents/', include('camp.api.v2.documents.urls', namespace='documents')),
    path('task/<task_id>/', endpoints.TaskStatus.as_view(), name='task-status'),
]
