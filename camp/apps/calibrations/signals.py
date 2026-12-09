"""
A version for the DefaultCalibration table, kept in the cache.

Anything cached from DefaultCalibration rows (monitors/meta/) carries the
version in its key. Saving or deleting a row (admin, ORM, loaddata) replaces
it once the change commits, which retires those entries. QuerySet.update(), raw SQL and
migrations (historical models) send no signal and leave it alone.
"""
import uuid

from django.core.cache import cache
from django.db import transaction
from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver

from camp.apps.calibrations.models import DefaultCalibration

DEFAULTS_VERSION_KEY = 'calibrations:defaults-version'


def defaults_version() -> str:
    """The current version; a missing one (restart, eviction) starts a new one."""
    version = cache.get(DEFAULTS_VERSION_KEY)
    if version is None:
        cache.add(DEFAULTS_VERSION_KEY, uuid.uuid4().hex, None)
        version = cache.get(DEFAULTS_VERSION_KEY)
    return version


def bump_defaults_version() -> None:
    cache.set(DEFAULTS_VERSION_KEY, uuid.uuid4().hex, None)


@receiver(post_save, sender=DefaultCalibration)
@receiver(post_delete, sender=DefaultCalibration)
def default_calibration_changed(sender, **kwargs):
    # After the commit: the admin and loaddata save inside a transaction, and a
    # request between an early bump and the commit would cache the old rows
    # under the new version. Outside a transaction it runs at once.
    transaction.on_commit(bump_defaults_version)
