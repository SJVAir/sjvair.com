from django.http import Http404

from resticus import generics

from camp.api.v2.ces.endpoints import WithinModeMixin
from camp.apps.hpi.models import HPI3

from .filters import HPI3Filter
from .serializers import HPI3Serializer


class HPI3Mixin:
    model = HPI3
    serializer_class = HPI3Serializer
    paginate = True
    filter_class = HPI3Filter

    def get_queryset(self):
        year = self.request.GET.get('year') or '2020'
        return (
            super().get_queryset()
            .filter(boundary__version=year)
        )


class HPI3List(WithinModeMixin, HPI3Mixin, generics.ListEndpoint):
    """List Healthy Places Index 3.0 scores for all census tracts for a given year (default 2020). Percentiles are 0-1; higher means healthier."""


class HPI3Detail(HPI3Mixin, generics.DetailEndpoint):
    """Retrieve the Healthy Places Index 3.0 score for a specific census tract."""
    def get_object(self):
        try:
            return self.get_queryset().get(
                boundary__region__external_id=self.kwargs['tract']
            )
        except HPI3.DoesNotExist:
            raise Http404
