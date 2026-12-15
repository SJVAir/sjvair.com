from camp.apps.regions.models import Region


def county_names():
    """Map each county's FIPS code (`countyfp`) to its display name, in one query.

    The imports store `countyfp` and `namelsad` ("Fresno County") on the
    county Region's metadata; the region name is the fallback.
    """
    names = {}
    for name, metadata in Region.objects.filter(type=Region.Type.COUNTY).values_list('name', 'metadata'):
        metadata = metadata or {}
        countyfp = metadata.get('countyfp')
        if countyfp:
            names[countyfp] = metadata.get('namelsad') or name
    return names


def region_tract_name(region_name, metadata, counties):
    """Like `tract_name`, from a tract region's `name` and `metadata` (no model instances)."""
    metadata = metadata or {}
    base = metadata.get('namelsad') or str(Region.TYPE_NAME_TEMPLATES[Region.Type.TRACT]).format(name=region_name)
    county = counties.get(metadata.get('countyfp'))
    return f'{base}, {county}' if county else base


def tract_name(boundary, counties):
    """A tract's friendly name: "Census Tract 1, Fresno County".

    Falls back to the tract's `namelsad` alone when its county isn't known,
    and to the regions name template ("Census Tract {name}") when `namelsad` is missing.
    """
    region = boundary.region
    return region_tract_name(region.name, region.metadata, counties)
