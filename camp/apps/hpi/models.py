from django.db import models
from django.utils.translation import gettext_lazy as _
from django_sqids import SqidsField, shuffle_alphabet

from camp.apps.ces.querysets import CESManager


class HPI3(models.Model):
    """
    California Healthy Places Index 3.0, one row per census tract Boundary
    (2010 and 2020 vintages). Values are stored as published: percentiles and
    shares are 0-1, blanks are NULL.
    """
    sqid = SqidsField(alphabet=shuffle_alphabet('hpi.HPI3'))
    boundary = models.OneToOneField(
        'regions.Boundary',
        on_delete=models.CASCADE,
        related_name='hpi3',
    )

    population = models.IntegerField(_('Total Population'), null=True)
    pct_group_quarters = models.FloatField(_('Population in Group Quarters (share)'), null=True)
    urban_type = models.CharField(_('Urban Type (2010 only)'), max_length=32, blank=True)
    leb = models.FloatField(_('Life Expectancy at Birth'), null=True)
    leb_p = models.FloatField(_('Life Expectancy at Birth Percentile'), null=True)

    hpi = models.FloatField(_('HPI Score'), null=True)
    hpi_p = models.FloatField(_('HPI Score Percentile'), null=True)
    hpi_quartile = models.SmallIntegerField(_('HPI Quartile'), null=True)
    least_healthy_25pct = models.BooleanField(_('Least Healthy 25%'), null=True)

    # --- Policy Action Areas ---
    economic = models.FloatField(_('Economic'), null=True)
    economic_p = models.FloatField(_('Economic Percentile'), null=True)
    education = models.FloatField(_('Education'), null=True)
    education_p = models.FloatField(_('Education Percentile'), null=True)
    social = models.FloatField(_('Social'), null=True)
    social_p = models.FloatField(_('Social Percentile'), null=True)
    transportation = models.FloatField(_('Transportation'), null=True)
    transportation_p = models.FloatField(_('Transportation Percentile'), null=True)
    neighborhood = models.FloatField(_('Neighborhood'), null=True)
    neighborhood_p = models.FloatField(_('Neighborhood Percentile'), null=True)
    housing = models.FloatField(_('Housing'), null=True)
    housing_p = models.FloatField(_('Housing Percentile'), null=True)
    clean_enviro = models.FloatField(_('Clean Environment'), null=True)
    clean_enviro_p = models.FloatField(_('Clean Environment Percentile'), null=True)
    insurance = models.FloatField(_('Healthcare Access'), null=True)
    insurance_p = models.FloatField(_('Healthcare Access Percentile'), null=True)

    # --- Indicators ---
    abovepoverty = models.FloatField(_('Above Poverty'), null=True)
    abovepoverty_p = models.FloatField(_('Above Poverty Percentile'), null=True)
    automobile = models.FloatField(_('Automobile Access'), null=True)
    automobile_p = models.FloatField(_('Automobile Access Percentile'), null=True)
    bachelorsed = models.FloatField(_("Bachelor's Education or Higher"), null=True)
    bachelorsed_p = models.FloatField(_("Bachelor's Education or Higher Percentile"), null=True)
    censusresponse = models.FloatField(_('Census Response'), null=True)
    censusresponse_p = models.FloatField(_('Census Response Percentile'), null=True)
    commute = models.FloatField(_('Active Commuting'), null=True)
    commute_p = models.FloatField(_('Active Commuting Percentile'), null=True)
    dieselpm = models.FloatField(_('Diesel PM'), null=True)
    dieselpm_p = models.FloatField(_('Diesel PM Percentile'), null=True)
    employed = models.FloatField(_('Employed'), null=True)
    employed_p = models.FloatField(_('Employed Percentile'), null=True)
    water_contam = models.FloatField(_('Drinking Water Contaminants'), null=True)
    water_contam_p = models.FloatField(_('Drinking Water Contaminants Percentile'), null=True)
    homeownership = models.FloatField(_('Homeownership'), null=True)
    homeownership_p = models.FloatField(_('Homeownership Percentile'), null=True)
    houserepair = models.FloatField(_('Housing Repair'), null=True)
    houserepair_p = models.FloatField(_('Housing Repair Percentile'), null=True)
    inhighschool = models.FloatField(_('In High School'), null=True)
    inhighschool_p = models.FloatField(_('In High School Percentile'), null=True)
    inpreschool = models.FloatField(_('In Preschool'), null=True)
    inpreschool_p = models.FloatField(_('In Preschool Percentile'), null=True)
    insured = models.FloatField(_('Health Insurance'), null=True)
    insured_p = models.FloatField(_('Health Insurance Percentile'), null=True)
    ownsevere = models.FloatField(_('Owner Severe Housing Cost Burden'), null=True)
    ownsevere_p = models.FloatField(_('Owner Severe Housing Cost Burden Percentile'), null=True)
    ozone = models.FloatField(_('Ozone'), null=True)
    ozone_p = models.FloatField(_('Ozone Percentile'), null=True)
    parkaccess = models.FloatField(_('Park Access'), null=True)
    parkaccess_p = models.FloatField(_('Park Access Percentile'), null=True)
    percapitaincome = models.FloatField(_('Per Capita Income'), null=True)
    percapitaincome_p = models.FloatField(_('Per Capita Income Percentile'), null=True)
    pm25 = models.FloatField(_('PM2.5'), null=True)
    pm25_p = models.FloatField(_('PM2.5 Percentile'), null=True)
    rentsevere = models.FloatField(_('Renter Severe Housing Cost Burden'), null=True)
    rentsevere_p = models.FloatField(_('Renter Severe Housing Cost Burden Percentile'), null=True)
    retail = models.FloatField(_('Retail Density'), null=True)
    retail_p = models.FloatField(_('Retail Density Percentile'), null=True)
    treecanopy = models.FloatField(_('Tree Canopy'), null=True)
    treecanopy_p = models.FloatField(_('Tree Canopy Percentile'), null=True)
    uncrowded = models.FloatField(_('Uncrowded Housing'), null=True)
    uncrowded_p = models.FloatField(_('Uncrowded Housing Percentile'), null=True)
    voting = models.FloatField(_('Voting'), null=True)
    voting_p = models.FloatField(_('Voting Percentile'), null=True)

    # --- Demographics (shares) ---
    pop_latino_pct = models.FloatField(_('Hispanic/Latino Population (share)'), null=True)
    pop_white_pct = models.FloatField(_('White Population (share)'), null=True)
    pop_black_pct = models.FloatField(_('Black Population (share)'), null=True)
    pop_asian_pct = models.FloatField(_('Asian Population (share)'), null=True)
    pop_multiple_pct = models.FloatField(_('Multiple Races Population (share)'), null=True)
    pop_native_pct = models.FloatField(_('American Indian and Alaska Native Population (share)'), null=True)
    pop_pacisl_pct = models.FloatField(_('Pacific Islander Population (share)'), null=True)
    pop_other_pct = models.FloatField(_('Other Race Population (share)'), null=True)

    source_version = models.DateField(_('Source File Date'), null=True)

    objects = CESManager()

    class Meta:
        verbose_name = _('Healthy Places Index 3.0')
        verbose_name_plural = _('Healthy Places Index 3.0 Records')
        ordering = ['boundary__region__external_id']

    @property
    def region(self):
        return self.boundary.region

    @property
    def census_year(self):
        return self.boundary.version

    @property
    def tract(self):
        return self.boundary.region.external_id

    def __str__(self):
        return f'HPI3 — {self.tract} ({self.census_year})'
