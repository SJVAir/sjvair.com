"""
One list of every Healthy Places Index field, shared by the catalog, the
meta endpoint, the scales and the values endpoint so they can't disagree.

Ids (`hpi-*`) are permanent. Strings shown to people are lazy translations;
ids, keys, units and links are plain strings.
"""
from dataclasses import dataclass
from typing import Literal

from django.utils.translation import gettext_lazy as _


VERSION = '3.0'
VINTAGE = {'data_years': '2015–2019', 'published': 2022, 'tract_year': 2020}

POLICY_SITE = 'https://policies.healthyplacesindex.org'


@dataclass(frozen=True)
class HPIField:
    id: str
    label: str
    units: str
    model_field: str
    group: str
    role: Literal['overall', 'policy-area', 'indicator', 'context']
    format: Literal['percent', 'number', 'currency']
    precision: int
    percentile: bool
    healthier: Literal['higher', 'lower'] | None
    source: str
    summary: str
    description: str
    link: str | None
    weight: float | None = None


def _overall(id, label, units, model_field, precision, source, summary, description, healthier='higher'):
    return HPIField(
        id=id, label=label, units=units, model_field=model_field, group='overall',
        role='overall', format='number', precision=precision, percentile=True,
        healthier=healthier, source=source, summary=summary, description=description,
        link=None,
    )


def _area(id, slug, label, model_field, weight, summary, description):
    return HPIField(
        id=id, label=label, units='score', model_field=model_field, group=slug,
        role='policy-area', format='number', precision=2, percentile=True,
        healthier='higher', source='HPI 3.0, 2022', summary=summary, description=description,
        link=f'{POLICY_SITE}/{slug}', weight=weight,
    )


def _indicator(id, label, group, model_field, units, format, precision, healthier, source,
               text, slug):
    return HPIField(
        id=id, label=label, units=units, model_field=model_field, group=group,
        role='indicator', format=format, precision=precision, percentile=True,
        healthier=healthier, source=source, summary=text, description=text,
        link=f'{POLICY_SITE}/{group}/{slug}' if slug else None,
    )


def _context(id, label, model_field, units, format, precision, text):
    return HPIField(
        id=id, label=label, units=units, model_field=model_field, group='context',
        role='context', format=format, precision=precision, percentile=False,
        healthier=None, source='As published with HPI 3.0', summary=text, description=text,
        link=None,
    )


def _share(id, label, model_field, text):
    return _context(id, label, model_field, '%', 'percent', 0, text)


_ACS = 'ACS 2015–2019'

HPI_FIELDS: tuple[HPIField, ...] = (
    # --- Overall ---
    _overall(
        'hpi-score', _('Healthy Places Index score'), 'score', 'hpi', 2, 'HPI 3.0, 2022',
        _("How healthy a neighborhood's conditions are, compared with every California census tract."),
        _('The California Healthy Places Index combines 23 community conditions, such as income, '
          'education, housing and clean air, that are linked to how long people live. Each census '
          'tract is ranked against about 7,800 California tracts: a rank of 30% means healthier '
          'conditions than 30% of them. Most of the data is from 2015 to 2019.'),
    ),
    _overall(
        'hpi-life-expectancy', _('Life expectancy at birth'), 'years', 'leb', 1,
        'CDC USALEEP, 2010–2015',
        _('How many years a baby born here can expect to live, on average.'),
        _("Estimated by the CDC's small-area life expectancy project from deaths in 2010 to 2015. "
          'HPI chose and weighted its conditions by how closely they track life expectancy; it '
          "isn't part of the HPI score."),
    ),

    # --- Policy action areas, in weight order ---
    _area(
        'hpi-economic', 'economic', _('Economic'), 'economic', 0.35,
        _('Jobs, income and poverty.'),
        _('Whether people can afford the basics of a healthy life: employment, income per person, '
          'and the share of people living above twice the poverty line. The largest part of the '
          'HPI score (35%).'),
    ),
    _area(
        'hpi-education', 'education', _('Education'), 'education', 0.18,
        _('School enrollment and college degrees.'),
        _("Preschool and high school enrollment, and adults with a bachelor's degree or higher. "
          '18% of the HPI score.'),
    ),
    _area(
        'hpi-social', 'social', _('Social'), 'social', 0.13,
        _('Voting and census response.'),
        _('How engaged and represented a community is: turnout in the 2020 general election and '
          'response to the 2020 census. 13% of the HPI score.'),
    ),
    _area(
        'hpi-transportation', 'transportation', _('Transportation'), 'transportation', 0.13,
        _('Car access, and walking, biking or transit to work.'),
        _('Households with a car, and workers who walk, bike or take transit to work. 13% of the '
          'HPI score.'),
    ),
    _area(
        'hpi-housing', 'housing', _('Housing'), 'housing', 0.053,
        _('Homeownership, housing quality, crowding and housing costs.'),
        _('Homeownership, homes with complete kitchens and plumbing, uncrowded homes, and '
          "low-income households that don't spend more than half their income on housing. 5.3% "
          'of the HPI score.'),
    ),
    _area(
        'hpi-healthcare-access', 'healthcare-access', _('Healthcare access'), 'insurance', 0.053,
        _('Adults with health insurance.'),
        _('The share of adults aged 18 to 64 with health insurance. 5.3% of the HPI score.'),
    ),
    _area(
        'hpi-clean-environment', 'clean-environment', _('Clean environment'), 'clean_enviro',
        0.052,
        _('Air pollution and drinking water.'),
        _('Fine particles (PM2.5), ozone, diesel particulate matter and drinking water '
          "contaminants, from California's CalEnviroScreen. These are estimates for 2011 to "
          '2019, not SJVAir measurements. 5.2% of the HPI score.'),
    ),
    _area(
        'hpi-neighborhood', 'neighborhood', _('Neighborhood'), 'neighborhood', 0.052,
        _('Parks, trees, and shops and services nearby.'),
        _('Park access, tree canopy, and the density of shops, food stores, entertainment and '
          'schools. 5.2% of the HPI score.'),
    ),

    # --- Indicators, grouped by area in weight order ---
    _indicator(
        'hpi-above-poverty', _('Above poverty'), 'economic', 'abovepoverty', '%', 'percent', 0,
        'higher', _ACS,
        _('The share of people whose income is more than twice the federal poverty level.'),
        'above-poverty',
    ),
    _indicator(
        'hpi-employed', _('Employed'), 'economic', 'employed', '%', 'percent', 0, 'higher', _ACS,
        _('The share of people aged 25 to 64 who have a job.'), 'employed',
    ),
    _indicator(
        'hpi-per-capita-income', _('Income per person'), 'economic', 'percapitaincome', 'USD',
        'currency', 0, 'higher', _ACS,
        _('Average income per person, in dollars a year.'), 'per-capita-income',
    ),
    _indicator(
        'hpi-bachelors-education', _("Bachelor's degree or higher"), 'education', 'bachelorsed',
        '%', 'percent', 0, 'higher', _ACS,
        _("The share of adults over 25 with a bachelor's degree or higher."),
        "bachelor's-education",
    ),
    _indicator(
        'hpi-high-school-enrollment', _('High school enrollment'), 'education', 'inhighschool',
        '%', 'percent', 0, 'higher', _ACS,
        _('The share of 15- to 17-year-olds enrolled in school.'), 'high-school-enrollment',
    ),
    _indicator(
        'hpi-preschool-enrollment', _('Preschool enrollment'), 'education', 'inpreschool', '%',
        'percent', 0, 'higher', _ACS,
        _('The share of 3- and 4-year-olds enrolled in preschool.'), 'preschool-enrollment',
    ),
    _indicator(
        'hpi-voting', _('Voting'), 'social', 'voting', '%', 'percent', 0, 'higher',
        'UC Berkeley, 2020',
        _('The share of registered voters who voted in the 2020 general election.'), 'voting',
    ),
    _indicator(
        'hpi-census-response', _('Census response'), 'social', 'censusresponse', '%', 'percent',
        0, 'higher', 'Census, 2020',
        _('The share of households that answered the 2020 census.'), 'census-response',
    ),
    _indicator(
        'hpi-automobile-access', _('Car access'), 'transportation', 'automobile', '%', 'percent',
        0, 'higher', _ACS,
        _('The share of households with a car.'), 'automobile-access',
    ),
    _indicator(
        'hpi-active-commuting', _('Walking, biking or transit to work'), 'transportation',
        'commute', '%', 'percent', 0, 'higher', _ACS,
        _("The share of workers who walk, bike or take transit to work (people working from home "
          "aren't counted)."),
        'active-commuting',
    ),
    _indicator(
        'hpi-homeownership', _('Homeownership'), 'housing', 'homeownership', '%', 'percent', 0,
        'higher', _ACS,
        _('The share of occupied homes lived in by their owners.'), 'homeownership',
    ),
    _indicator(
        'hpi-housing-habitability', _('Complete kitchens and plumbing'), 'housing', 'houserepair',
        '%', 'percent', 0, 'higher', 'CHAS 2014–2018',
        _('The share of homes with a complete kitchen and plumbing.'), 'housing-habitability',
    ),
    _indicator(
        'hpi-uncrowded-housing', _('Uncrowded housing'), 'housing', 'uncrowded', '%', 'percent',
        0, 'higher', _ACS,
        _('The share of homes with no more than one person per room.'), 'uncrowded-housing',
    ),
    _indicator(
        'hpi-homeowner-cost-burden', _('Low-income homeowners with severe housing costs'),
        'housing', 'ownsevere', '%', 'percent', 0, 'lower', 'CHAS 2014–2018',
        _('The share of low-income homeowners who spend more than half their income on housing. '
          'Lower is healthier.'),
        'severely-cost-burdened-low-income-homeowners',
    ),
    _indicator(
        'hpi-renter-cost-burden', _('Low-income renters with severe housing costs'), 'housing',
        'rentsevere', '%', 'percent', 0, 'lower', 'CHAS 2013–2017',
        _('The share of low-income renters who spend more than half their income on housing. '
          'Lower is healthier.'),
        'severely-cost-burdened-low-income-renters',
    ),
    _indicator(
        'hpi-insured-adults', _('Adults with health insurance'), 'healthcare-access', 'insured',
        '%', 'percent', 0, 'higher', _ACS,
        _('The share of adults aged 18 to 64 with health insurance.'), 'insured-adults',
    ),
    _indicator(
        'hpi-pm25', _('Fine particles (PM2.5)'), 'clean-environment', 'pm25', 'µg/m³', 'number',
        1, 'lower', 'CalEPA, 2015–2017',
        _('The yearly average of fine particle pollution (PM2.5), 2015 to 2017, estimated by '
          "California's CalEnviroScreen. Not an SJVAir measurement. Lower is healthier."),
        'fine-particulate-matter-(pm2.5)',
    ),
    _indicator(
        'hpi-ozone', _('Ozone'), 'clean-environment', 'ozone', 'ppm', 'number', 3, 'lower',
        'CalEPA, 2017–2019',
        _("Summer ozone: the average of each day's highest 8-hour ozone, May to October, 2017 to "
          '2019, estimated by CalEnviroScreen. Not an SJVAir measurement. Lower is healthier.'),
        'ozone',
    ),
    _indicator(
        'hpi-diesel-pm', _('Diesel particulate matter'), 'clean-environment', 'dieselpm',
        'tons/year', 'number', 2, 'lower', 'CalEPA, 2016',
        _('Diesel particulate emissions from on-road and off-road engines in and around the '
          'tract, in 2016. Lower is healthier.'),
        'diesel-particulate-matter',
    ),
    _indicator(
        'hpi-drinking-water', _('Drinking water contaminants'), 'clean-environment',
        'water_contam', 'index', 'number', 0, 'lower', 'CalEPA (CalEnviroScreen 4.0), 2011–2019',
        _("CalEnviroScreen's drinking water contaminant index, from contaminants measured in "
          'local water systems, 2011 to 2019. Lower is healthier.'),
        'safe-drinking-water',
    ),
    _indicator(
        'hpi-park-access', _('Park access'), 'neighborhood', 'parkaccess', '%', 'percent', 0,
        'higher', 'GreenInfo, 2012',
        _('The share of people living within half a mile of a park, beach or open space larger '
          'than an acre.'),
        'park-access',
    ),
    _indicator(
        'hpi-tree-canopy', _('Tree canopy'), 'neighborhood', 'treecanopy', '%', 'percent', 0,
        'higher', 'NLCD, 2011',
        _('How much of the area is shaded by trees, weighted toward where people live.'),
        'tree-canopy',
    ),
    _indicator(
        'hpi-retail-density', _('Shops and services nearby'), 'neighborhood', 'retail',
        'jobs per acre', 'number', 1, 'higher', 'LODES, 2014–2018',
        _('Jobs per acre in shops, food stores, entertainment and schools: a sign of how many '
          'everyday places are nearby.'),
        'retail-density',
    ),

    # --- Context ---
    _context(
        'hpi-population', _('Population'), 'population', 'people', 'number', 0,
        _('The number of people living in the tract.'),
    ),
    _context(
        'hpi-group-quarters', _('Living in group quarters'), 'pct_group_quarters', '%', 'percent',
        0,
        _('The share of residents living in dorms, nursing homes, prisons and similar places. '
          'HPI leaves out tracts where this is half or more.'),
    ),
    _share(
        'hpi-hispanic-latino', _('Hispanic or Latino'), 'pop_latino_pct',
        _('The share of residents who are Hispanic or Latino, as published with HPI.'),
    ),
    _share(
        'hpi-white', _('White'), 'pop_white_pct',
        _('The share of residents who are White, as published with HPI.'),
    ),
    _share(
        'hpi-black', _('Black'), 'pop_black_pct',
        _('The share of residents who are Black, as published with HPI.'),
    ),
    _share(
        'hpi-asian', _('Asian'), 'pop_asian_pct',
        _('The share of residents who are Asian, as published with HPI.'),
    ),
    _share(
        'hpi-multiracial', _('Two or more races'), 'pop_multiple_pct',
        _('The share of residents who are of two or more races, as published with HPI.'),
    ),
    _share(
        'hpi-american-indian', _('American Indian and Alaska Native'), 'pop_native_pct',
        _('The share of residents who are American Indian and Alaska Native, as published with '
          'HPI.'),
    ),
    _share(
        'hpi-pacific-islander', _('Pacific Islander'), 'pop_pacisl_pct',
        _('The share of residents who are Pacific Islander, as published with HPI.'),
    ),
    _share(
        'hpi-other-race', _('Another race'), 'pop_other_pct',
        _('The share of residents who are of another race, as published with HPI.'),
    ),
)

FIELDS_BY_ID: dict[str, HPIField] = {f.id: f for f in HPI_FIELDS}


def _ids(role=None, group=None):
    return [
        f.id for f in HPI_FIELDS
        if (role is None or f.role == role) and (group is None or f.group == group)
    ]


GROUPS: tuple[dict, ...] = (
    {'key': 'overall', 'label': _('Overall'), 'entry_types': _ids(role='overall')},
    *(
        {
            'key': f.group,
            'label': f.label,
            'entry_type': f.id,
            'weight': f.weight,
            'entry_types': _ids(role='indicator', group=f.group),
        }
        for f in HPI_FIELDS if f.role == 'policy-area'
    ),
    {'key': 'context', 'label': _('About the people'), 'entry_types': _ids(role='context')},
)

TEXTS: dict = {
    'percentile': _('Healthier conditions than {percent} of California census tracts'),
    'field_percentile': _('Better than {percent} of California census tracts'),
    'quartile': {
        1: _('Least healthy 25% of California tracts'),
        2: _('Second quartile'),
        3: _('Third quartile'),
        4: _('Healthiest 25% of California tracts'),
    },
    'not_scored': _(
        "HPI doesn't score this tract: it has fewer than 1,500 residents, or half or more live "
        'in group quarters such as dorms, nursing homes or prisons.'
    ),
    'not_covered': _('No Healthy Places Index data for this tract.'),
    'no_score_label': _('No HPI score'),
    'no_value': _('HPI has no value for this here.'),
    'estimates': _(
        "Healthy Places Index values are estimates, mostly for 2015 to 2019. They aren't SJVAir "
        'measurements.'
    ),
}

ATTRIBUTION: dict = {
    'credit': _(
        'California Healthy Places Index, Public Health Alliance of Southern California'
    ),
    'citation': (
        'Bodenreider C, Damicis A, Delaney T, et al. California Healthy Places Index 3.0. Public '
        'Health Alliance of Southern California; 2022. Technical report. Accessed {date}. '
        'https://files.healthyplacesindex.org/CA_HPI_3_Technical_Report.pdf'
    ),
    'copyright': (
        '(c) Copyright 2024 Public Health Alliance of Southern California. All rights reserved. '
        'HPI, HEALTHY PLACES INDEX, and the PUBLIC HEALTH ALLIANCE OF SOUTHERN CALIFORNIA names '
        'and logos are trademarks or registered trademarks of Public Health Alliance of Southern '
        'California, fiscally administered by the Public Health Institute. Other product and '
        'company names and logos referenced herein are the trademarks of their respective '
        'owners.\n'
        'Use, reproduction and distribution of HPI and associated materials is for noncommercial '
        'purposes only, and should include proper attribution to the Public Health Alliance of '
        'Southern California, including copyright and trademark logos. Use of this material does '
        'not imply endorsement by the Public Health Alliance of Southern California.\n'
        'The Public Health Alliance of Southern California does not represent or guarantee the '
        'accuracy, completeness, or suitability of the information contained herein, which '
        'information is provided as-is without warranties of any kind, including without '
        'limitation, the implied warranties of merchantability, fitness for a particular purpose '
        'and non-infringement. To the extent permitted under applicable law, under no '
        'circumstances shall the Public Health Alliance of Southern California, its fiscal '
        'administrator the Public Health Institute, or its affiliates be liable for any '
        'consequential, incidental, special, or indirect damages resulting from use of this '
        'information.'
    ),
    'license': _(
        'Noncommercial use only, with attribution to the Public Health Alliance of Southern '
        'California.'
    ),
    'url': 'https://www.healthyplacesindex.org/',
    'logo': None,
}
