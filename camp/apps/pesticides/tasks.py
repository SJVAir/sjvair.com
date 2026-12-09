from constance import config as constance_config
from django.utils import timezone
from django_huey import db_periodic_task, db_task, get_queue
from huey import crontab


# Heroku can kill a worker mid-task (deploys, daily restarts). A lock without
# a TTL would then be stranded and every later run would silently skip, so
# each TTL is longer than the slowest run and shorter than the schedule.


@db_periodic_task(crontab(minute='0', hour='14'), priority=50)
def fetch_pesticide_notices():
    from camp.apps.pesticides import stats
    from camp.apps.pesticides.spraydays import fetch_applications
    with get_queue('primary').lock_task('fetch-pesticide-notices', ttl=2 * 60 * 60):
        # Bump even on failure: a partial fetch may have changed notices.
        try:
            fetch_applications()
            # Stamped only on success: the health check reads it, and the
            # newest notice's age can't tell a quiet winter week from a dead feed.
            constance_config.SPRAYDAYS_LAST_FETCH_AT = timezone.now()
        finally:
            stats.bump_notices_version()


@db_periodic_task(crontab(minute='15', hour='*/6'), priority=20)
def refresh_pesticide_landing_stats():
    from camp.apps.pesticides.stats import refresh_landing_stats
    with get_queue('primary').lock_task('refresh-pesticide-landing-stats', ttl=60 * 60):
        refresh_landing_stats()


@db_periodic_task(crontab(minute='40'), priority=10)
def warm_pesticide_caches():
    warm_pesticide_caches_now()


# Also queued by imports and rebuilds. Primary, not secondary: a full pass
# is a minute or so once per import, and secondary is for backfills and
# large imports.
@db_task(priority=10)
def warm_pesticide_caches_now():
    from camp.apps.pesticides import warm
    with get_queue('primary').lock_task('warm-pesticide-caches', ttl=50 * 60):
        warm.warm()
