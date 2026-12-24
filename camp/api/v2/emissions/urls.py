from django.urls import path

from . import areas, dairies, endpoints, geojson, meta, methane, places, schools, wells

app_name = 'emissions'

urlpatterns = [
    path('', endpoints.FacilityList.as_view(), name='list'),
    path('meta/', meta.EmissionsMeta.as_view(), name='meta'),
    path('years/', endpoints.YearList.as_view(), name='years'),
    path('areas/', areas.AreaValues.as_view(), name='areas'),
    path('facilities/geojson/', geojson.FacilityGeoJSON.as_view(), name='geojson'),
    path('places/', places.PlaceSearch.as_view(), name='places'),
    path('districts/', geojson.DistrictList.as_view(), name='districts'),
    path('dairies/geojson/', dairies.DairyGeoJSON.as_view(), name='dairy-geojson'),
    path('dairies/counties/', dairies.DairyCounties.as_view(), name='dairy-counties'),
    path('dairies/areas/', dairies.DairyCounties.as_view(), name='dairy-areas'),
    path('dairies/<str:sqid>/', dairies.DairyDetail.as_view(), name='dairy-detail'),
    path('wells/geojson/', wells.WellGeoJSON.as_view(), name='wells-geojson'),
    path('wells/areas/', wells.WellAreas.as_view(), name='wells-areas'),
    path('schools/geojson/', schools.SchoolGeoJSON.as_view(), name='schools-geojson'),
    path('wells/<str:sqid>/', wells.WellDetail.as_view(), name='well-detail'),
    path('methane/geojson/', methane.MethaneGeoJSON.as_view(), name='methane-geojson'),
    path('methane/recent/', methane.MethaneRecent.as_view(), name='methane-recent'),
    path('methane/sources/<str:sqid>/plumes/', methane.SourcePlumes.as_view(), name='methane-plumes'),
    path('<str:facility_id>/', endpoints.FacilityDetail.as_view(), name='detail'),
]
