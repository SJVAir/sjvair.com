import django_filters
from resticus.filters import FilterSet

from camp.api.v2.ces.filters import WITHIN_MODE_HELP, filter_by_region
from camp.apps.hpi.models import HPI3

COMPARISONS = ['exact', 'lt', 'lte', 'gt', 'gte']


class HPI3Filter(FilterSet):
    # Declared here so `year` shows up in the generated OpenAPI schema; the
    # actual default-to-2020 behavior is applied in HPI3Mixin.get_queryset().
    year = django_filters.CharFilter(field_name='boundary__version')
    region_id = django_filters.CharFilter(method='filter_region_id')
    within_mode = django_filters.CharFilter(method='noop', help_text=WITHIN_MODE_HELP)

    def noop(self, queryset, name, value):
        return queryset

    def filter_region_id(self, queryset, name, value):
        return filter_by_region(queryset, value, self.data.get('within_mode'))

    class Meta:
        model = HPI3
        fields = {
            'hpi': COMPARISONS,
            'hpi_p': COMPARISONS,
            'hpi_quartile': ['exact'],
            'least_healthy_25pct': ['exact'],
            'economic_p': COMPARISONS,
            'education_p': COMPARISONS,
            'social_p': COMPARISONS,
            'transportation_p': COMPARISONS,
            'neighborhood_p': COMPARISONS,
            'housing_p': COMPARISONS,
            'clean_enviro_p': COMPARISONS,
            'insurance_p': COMPARISONS,
            'pm25_p': COMPARISONS,
            'ozone_p': COMPARISONS,
            'dieselpm_p': COMPARISONS,
        }
