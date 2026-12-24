"""
The public API side of Carbon Mapper's methane data (camp/apps/emissions/methane.py
does the reading, models.py the license text): the sources GeoJSON the maps'
overlay used to fetch same-origin, plus a source's plumes for the popup's
image stepper, and the recent sources for other clients' maps. Carbon
Mapper's terms are non-commercial and need its credit on every rendering:
clients read it from emissions/meta/, and the explorer's pages carry it.
"""
from django.contrib.gis.geos import Point
from django.http import Http404
from resticus import generics, http

from camp.apps.emissions import methane
from camp.apps.emissions.models import MethaneSource
from camp.utils.views import CachedEndpointMixin

from .mapareas import get_shape


class MethaneCachedEndpointMixin(CachedEndpointMixin):
    """Response caching that a Carbon Mapper import (methane.clear_caches) invalidates."""

    def get_view_cache_key(self):
        return f'{super().get_view_cache_key()}|g:{methane.generation()}'


def inside(features, shape):
    """The features whose point is in `shape` (mapareas.get_shape), all of them without one."""
    if shape is None:
        return features
    prepared = shape.prepared
    return [feature for feature in features if prepared.contains(Point(*feature['geometry']['coordinates'], srid=4326))]


class MethaneGeoJSONBase(generics.Endpoint):
    # get() lives on this un-cached base so the mixin's get() on the
    # subclass is the one dispatched to (the explorer endpoints' pattern).
    def get(self, request):
        if not methane.enabled():
            raise Http404('No methane sources imported.')
        collection = methane.collection()
        # An area page's map: only the sources inside its (perhaps widened) area.
        shape, _, error = get_shape(request)
        if error:
            return http.Http400({'error': error})
        if shape is not None:
            collection = dict(collection, features=inside(collection['features'], shape))
        # The Methane tab's sector groups (methane.table_filters), so its map shows what its table lists.
        groups = methane.table_filters(request.GET)['groups']
        if groups is not None:
            collection = dict(collection, features=[feature for feature in collection['features'] if feature['properties']['group'] in groups])
        return collection


class MethaneGeoJSON(MethaneCachedEndpointMixin, MethaneGeoJSONBase):
    """
    Every CH4 source Carbon Mapper has published for the covered counties,
    as GeoJSON points for the map overlay: sector group, Carbon Mapper's
    rate estimate and uncertainty, and detection counts; ?region= or
    ?lat=&lng=&radius= (with ?buffer=) narrows them to an area page's, and
    ?sector= (comma-joined groups: oil-gas, livestock, waste, other) to
    Carbon Mapper's sector groups. The credit is in emissions/meta/, not the
    payload. 404 until an import has run. Cached a day; a re-import
    (methane.clear_caches) invalidates it.
    """
    cache_timeout = 60 * 60 * 24


class MethaneRecentBase(generics.Endpoint):
    def get(self, request):
        if not methane.enabled():
            return http.Http404({'error': 'No methane sources imported.'})
        shape, _, error = get_shape(request)
        if error:
            return http.Http400({'error': error})
        groups = [value.strip() for item in request.GET.getlist('sector') for value in item.split(',') if value.strip()]
        unknown = [value for value in groups if value not in methane.GROUP_COLORS]
        if unknown:
            return http.Http400({'error': f'sector must be any of {", ".join(methane.GROUP_COLORS)}.'})
        features = inside(methane.recent_features(request.build_absolute_uri), shape)
        if groups:
            features = [feature for feature in features if feature['properties']['group'] in groups]
        return {
            'type': 'FeatureCollection',
            'properties': {'sources': len(features), 'imported': methane.stamp().imported_at.date().isoformat()},
            'features': features,
        }


class MethaneRecent(MethaneCachedEndpointMixin, MethaneRecentBase):
    """
    The CH4 sources whose newest plume was flown in the last
    settings.METHANE_RECENT_MONTHS months, as MethaneGeoJSON's features, for
    maps outside the explorer. Two differences in a feature's `plume`: its
    `image_url` is absolute (null when no image is stored), and it has the
    plume's own `rate`, `unc` and `rate_text` (the feature's are the
    source's). Takes MethaneGeoJSON's params, but an unknown ?sector= is a
    400. 404 until an import has run. The window's label, the sector groups'
    colors, the credit and the explorer links are in emissions/meta/.
    """
    cache_timeout = 60 * 60 * 24
    cache_encoded = True

    def get_view_cache_key(self):
        # The image URLs carry the origin, and the window moves at midnight Pacific.
        origin = self.request.build_absolute_uri('/')
        return f'{super().get_view_cache_key()}|o:{origin}|since:{methane.recent_cutoff().date()}'

    def get(self, request, *args, **kwargs):
        response = super().get(request, *args, **kwargs)
        response['Cache-Control'] = 'public, max-age=3600' if response.status_code == 200 else 'no-cache'
        return response


class SourcePlumesBase(generics.Endpoint):
    def get(self, request, sqid):
        source = MethaneSource.objects.filter(sqid=sqid, gas=MethaneSource.Gas.CH4).first()
        if source is None:
            raise Http404('No such methane source.')
        return methane.source_plumes(source)


class SourcePlumes(MethaneCachedEndpointMixin, SourcePlumesBase):
    """
    One source's plumes (Carbon Mapper detections), newest first: platform,
    instrument, rate/uncertainty (+ `rate_text`), wind speed/direction, and
    `bounds` as the 4 corner coordinates ([[minlon,maxlat],[maxlon,maxlat],
    [maxlon,minlat],[minlon,minlat]]) a MapLibre image source wants for
    draping the plume PNG, plus `image_url` (the stored image's URL, null
    when there isn't one yet). 404 for an unknown source. Cached under the
    methane generation; a re-import invalidates it.
    """
    cache_timeout = 60 * 60 * 24
