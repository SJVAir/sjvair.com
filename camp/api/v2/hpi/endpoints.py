from django import forms
from django.http import Http404

from resticus import generics, http

from camp.api.v2.ces.endpoints import WithinModeMixin
from camp.apps.hpi import fields as hpi_fields
from camp.apps.hpi.models import HPI3
from camp.apps.hpi.names import county_names, region_tract_name, tract_name
from camp.apps.hpi.scales import get_hpi_outline_scale, get_hpi_scales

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
    """Healthy Places Index 3.0 metadata: groups, fields, texts, attribution and scales.

    Each field's `column` is the key of its value in a tract record from `3.0/` and `3.0/<tract>/`;
    a field with `percentile: true` has its percentile at `<column>_p`.
    """

    def get(self, request, *args, **kwargs):
        fields = {
            f.id: {
                'column': f.model_field,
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
            'outline': get_hpi_outline_scale().to_json(),
        }
        response = http.Http200({'data': _plain(payload)})
        response['Cache-Control'] = 'public, max-age=3600'
        return response


class HPI3ValuesForm(forms.Form):
    # Documents the query string in the OpenAPI schema; the endpoint validates `field` itself.
    field = forms.ChoiceField(
        choices=[(f.id, f.id) for f in hpi_fields.HPI_FIELDS],
        help_text='A Healthy Places Index entry type id, listed in 3.0/meta/.',
    )


class HPI3Values(generics.Endpoint):
    """One Healthy Places Index field for every 2020 census tract, in one unpaginated reply. Pass `?field=` with an HPI entry type id (see `3.0/meta/`)."""
    form_class = HPI3ValuesForm

    def get(self, request, *args, **kwargs):
        field_id = request.GET.get('field') or ''
        field = hpi_fields.FIELDS_BY_ID.get(field_id)
        if field is None:
            return http.Http400({'error': 'The field parameter must be a Healthy Places Index entry type, such as hpi-score.'})

        overall = field.id == 'hpi-score'
        columns = [field.model_field, 'hpi']
        if field.percentile:
            columns.append(f'{field.model_field}_p')
        if overall:
            columns += ['hpi_quartile', 'least_healthy_25pct']
        columns = list(dict.fromkeys(columns))
        rows = (
            HPI3.objects.filter(boundary__version='2020')
            .order_by('boundary__region__external_id')
            .values(
                'boundary__region__external_id', 'boundary__region__name',
                'boundary__region__metadata', *columns,
            )
        )

        counties = county_names()
        tracts = {}
        for row in rows:
            tract = {
                'name': region_tract_name(
                    row['boundary__region__name'], row['boundary__region__metadata'], counties
                ),
                'value': row[field.model_field],
                'percentile': row[f'{field.model_field}_p'] if field.percentile else None,
                'scored': row['hpi'] is not None,
            }
            if overall:
                tract['quartile'] = row['hpi_quartile']
                tract['least_healthy'] = row['least_healthy_25pct']
            tracts[row['boundary__region__external_id']] = tract

        response = http.Http200({'data': {'field': field.id, 'tracts': tracts}})
        response['Cache-Control'] = 'public, max-age=3600'
        return response
