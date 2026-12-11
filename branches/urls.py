from django.urls import path

from branches import views

urlpatterns = [
    path("", views.BranchListCreateView.as_view(), name="branches"),
    path("<int:id>/", views.BranchDetailView.as_view(), name="branch"),
    path("<int:id>/deactivate/", views.BranchDeactivateView.as_view(), name="branch-deactivate"),
    path("<int:id>/activate/", views.BranchActivateView.as_view(), name="branch-activate"),
]

# B17.6 (CR15): the same operations under /api/v1/locations/ (config/urls.py), new operation ids.
location_urlpatterns = [
    path("", views.LocationListCreateView.as_view(), name="locations"),
    path("<int:id>/", views.LocationDetailView.as_view(), name="location"),
    path("<int:id>/deactivate/", views.LocationDeactivateView.as_view(), name="location-deactivate"),
    path("<int:id>/activate/", views.LocationActivateView.as_view(), name="location-activate"),
]
