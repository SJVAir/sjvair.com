from collections import Counter

from django.test import TestCase

from camp.apps.hpi.fields import FIELDS_BY_ID, GROUPS, HPI_FIELDS
from camp.apps.hpi.models import HPI3


class HPIFieldsTests(TestCase):
    def test_ids_unique_and_prefixed(self):
        ids = [f.id for f in HPI_FIELDS]
        assert len(ids) == len(set(ids)) == 43
        assert all(i.startswith('hpi-') for i in ids)

    def test_every_model_field_exists(self):
        names = {f.name for f in HPI3._meta.get_fields()}
        assert all(f.model_field in names for f in HPI_FIELDS)

    def test_roles(self):
        roles = Counter(f.role for f in HPI_FIELDS)
        assert roles == {'overall': 2, 'policy-area': 8, 'indicator': 23, 'context': 10}

    def test_percentile_only_off_for_context(self):
        assert all(f.percentile == (f.role != 'context') for f in HPI_FIELDS)
        # every non-context field has a `<model_field>_p` column
        names = {f.name for f in HPI3._meta.get_fields()}
        assert all(f'{f.model_field}_p' in names for f in HPI_FIELDS if f.percentile)

    def test_groups_cover_every_field_once(self):
        # A policy area's own field is its group's `entry_type`; the rest are in `entry_types`.
        listed = [i for g in GROUPS for i in g['entry_types']]
        listed += [g['entry_type'] for g in GROUPS if 'entry_type' in g]
        assert sorted(listed) == sorted(FIELDS_BY_ID)

    def test_weights(self):
        weights = {g['key']: g['weight'] for g in GROUPS if 'weight' in g}
        assert weights == {'economic': 0.35, 'education': 0.18, 'social': 0.13,
                           'transportation': 0.13, 'housing': 0.053, 'healthcare-access': 0.053,
                           'clean-environment': 0.052, 'neighborhood': 0.052}

    def test_spot_checks(self):
        assert FIELDS_BY_ID['hpi-healthcare-access'].model_field == 'insurance'
        assert FIELDS_BY_ID['hpi-insured-adults'].model_field == 'insured'
        assert FIELDS_BY_ID['hpi-pm25'].healthier == 'lower'
        assert FIELDS_BY_ID['hpi-pm25'].units == 'µg/m³'
        assert FIELDS_BY_ID['hpi-group-quarters'].format == 'percent'
        assert FIELDS_BY_ID['hpi-population'].link is None
