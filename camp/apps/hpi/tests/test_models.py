import pytest
from django.db import IntegrityError, transaction
from django.test import TestCase

from camp.apps.hpi.models import HPI3


class HPI3ModelTests(TestCase):
    fixtures = ['hpi']

    def setUp(self):
        self.record = HPI3.objects.for_version('2020').for_tract('06019000201').get()

    def test_tract_property(self):
        assert self.record.tract == '06019000201'

    def test_census_year_property(self):
        assert self.record.census_year == '2020'

    def test_str(self):
        assert str(self.record) == 'HPI3 — 06019000201 (2020)'

    def test_for_version(self):
        assert HPI3.objects.for_version('2020').count() == 2
        assert HPI3.objects.for_version('2010').count() == 1

    def test_sqid_is_a_nonempty_string(self):
        assert isinstance(self.record.sqid, str)
        assert self.record.sqid

    def test_one_record_per_boundary(self):
        with pytest.raises(IntegrityError):
            with transaction.atomic():
                HPI3.objects.create(boundary=self.record.boundary)
