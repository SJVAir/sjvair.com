from django.contrib import admin
from django.utils.translation import gettext_lazy as _

from camp.apps.hpi.models import HPI3
from camp.utils.admin import ReadOnlyAdminMixin, admin_change_link


class CensusYearFilter(admin.SimpleListFilter):
    title = _('census year')
    parameter_name = 'census_year'

    def lookups(self, request, model_admin):
        versions = (
            model_admin.get_queryset(request)
            .order_by('-boundary__version')
            .values_list('boundary__version', flat=True)
            .distinct()
        )
        return [(version, version) for version in versions]

    def queryset(self, request, queryset):
        if self.value():
            return queryset.filter(boundary__version=self.value())
        return queryset


@admin.register(HPI3)
class HPI3Admin(ReadOnlyAdminMixin, admin.ModelAdmin):
    list_display = ['get_tract', 'get_census_year', 'hpi', 'get_hpi_p', 'hpi_quartile', 'least_healthy_25pct']
    list_filter = [CensusYearFilter, 'hpi_quartile', 'least_healthy_25pct']
    list_select_related = ['boundary__region']
    search_fields = ['boundary__region__external_id', 'boundary__region__name']
    readonly_fields = ['tract', 'census_year', 'get_region']

    @admin.display(description=_('Tract'), ordering='boundary__region__external_id')
    def get_tract(self, obj):
        return admin_change_link(obj.region, obj.tract)

    @admin.display(description=_('Census Year'), ordering='boundary__version')
    def get_census_year(self, obj):
        return obj.census_year

    @admin.display(description=_('HPI Percentile'), ordering='hpi_p')
    def get_hpi_p(self, obj):
        # Stored 0-1; shown as a 0-100 percentile, as people read it.
        if obj.hpi_p is None:
            return None
        return f'{obj.hpi_p * 100:.1f}'

    @admin.display(description=_('Region'))
    def get_region(self, obj):
        return admin_change_link(obj.region)

    fieldsets = [
        (None, {
            'fields': [
                'tract', 'census_year', 'get_region', 'population', 'pct_group_quarters',
                'urban_type', 'source_version', 'hpi', 'hpi_p', 'hpi_quartile',
                'least_healthy_25pct', 'leb', 'leb_p',
            ],
        }),
        (_('Policy Action Areas'), {
            'fields': [
                'economic', 'economic_p',
                'education', 'education_p',
                'social', 'social_p',
                'transportation', 'transportation_p',
                'neighborhood', 'neighborhood_p',
                'housing', 'housing_p',
                'clean_enviro', 'clean_enviro_p',
                'insurance', 'insurance_p',
            ],
            'classes': ['collapse'],
        }),
        (_('Indicators'), {
            'fields': [
                'abovepoverty', 'abovepoverty_p',
                'automobile', 'automobile_p',
                'bachelorsed', 'bachelorsed_p',
                'censusresponse', 'censusresponse_p',
                'commute', 'commute_p',
                'dieselpm', 'dieselpm_p',
                'employed', 'employed_p',
                'water_contam', 'water_contam_p',
                'homeownership', 'homeownership_p',
                'houserepair', 'houserepair_p',
                'inhighschool', 'inhighschool_p',
                'inpreschool', 'inpreschool_p',
                'insured', 'insured_p',
                'ownsevere', 'ownsevere_p',
                'ozone', 'ozone_p',
                'parkaccess', 'parkaccess_p',
                'percapitaincome', 'percapitaincome_p',
                'pm25', 'pm25_p',
                'rentsevere', 'rentsevere_p',
                'retail', 'retail_p',
                'treecanopy', 'treecanopy_p',
                'uncrowded', 'uncrowded_p',
                'voting', 'voting_p',
            ],
            'classes': ['collapse'],
        }),
        (_('Demographics'), {
            'fields': [
                'pop_latino_pct', 'pop_white_pct', 'pop_black_pct', 'pop_asian_pct',
                'pop_multiple_pct', 'pop_native_pct', 'pop_pacisl_pct', 'pop_other_pct',
            ],
            'classes': ['collapse'],
        }),
    ]
