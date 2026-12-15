from django.urls import path

from . import endpoints

app_name = 'hpi'

urlpatterns = [
    path('3.0/', endpoints.HPI3List.as_view(), name='hpi3-list'),
    path('3.0/meta/', endpoints.HPI3Meta.as_view(), name='hpi3-meta'),
    path('3.0/values/', endpoints.HPI3Values.as_view(), name='hpi3-values'),
    path('3.0/<str:tract>/', endpoints.HPI3Detail.as_view(), name='hpi3-detail'),
]
