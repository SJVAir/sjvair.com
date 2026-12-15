from django.http import Http404

from resticus import generics, http

from camp.api.v2.ces.endpoints import WithinModeMixin
from camp.apps.hpi import fields as hpi_fields
from camp.apps.hpi.models import HPI3
from camp.apps.hpi.names import county_names, tract_name
from camp.apps.hpi.scales import get_hpi_scales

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
            .select_related('boundary__region')
        )

    def serialize(self, source, *args, **kwargs):
        # One county lookup per request, however many rows are serialized.
        counties = county_names()
        if isinstance(source, HPI3):
            source.display_name = tract_name(source.boundary, counties)
        else:
            source = list(source)
            for row in source:
                row.display_name = tract_name(row.boundary, counties)
        return super().serialize(source, *args, **kwargs)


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


def _plain(value):
    """Recursively turn lazy translation strings into plain str."""
    if isinstance(value, dict):
        return {(k if isinstance(k, (int, float, bool)) or k is None else str(k)): _plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return str(value)


class HPI3Meta(generics.Endpoint):
    """Healthy Places Index 3.0 metadata: groups, fields, texts, attribution and scales."""

    def get(self, request, *args, **kwargs):
        fields = {
            f.id: {
                'role': f.role,
                'group': f.group,
                'format': f.format,
                'precision': f.precision,
                'percentile': f.percentile,
                'healthier': f.healthier,
                'source': f.source,
                'summary': f.summary,
                'description': f.description,
                'link': f.link,
            }
            for f in hpi_fields.HPI_FIELDS
        }
        texts = dict(hpi_fields.TEXTS)
        texts['quartile'] = {str(k): v for k, v in texts['quartile'].items()}
        payload = {
            'version': hpi_fields.VERSION,
            'vintage': hpi_fields.VINTAGE,
            'attribution': hpi_fields.ATTRIBUTION,
            'groups': list(hpi_fields.GROUPS),
            'fields': fields,
            'texts': texts,
            'scales': {id: scale.to_json() for id, scale in get_hpi_scales().items()},
        }
        response = http.Http200({'data': _plain(payload)})
        response['Cache-Control'] = 'public, max-age=3600'
        return response
