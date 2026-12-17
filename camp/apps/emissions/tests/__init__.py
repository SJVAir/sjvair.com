from camp.apps.emissions.models import SourceImport


def publish_pm25(report='a24_cei_facems_geoid', last_year=2024):
    """Stamp a finished full crawl of the pollution map, which is what makes PM2.5 the explorer's default."""
    return SourceImport.objects.create(
        source='pollution-map', version=report, notes={'report': report, 'complete': True, 'remaining': 0, 'last_year': last_year},
    )
