from django.urls import path

from services import customer_views, job_views, views

urlpatterns = [
    path("service-settings/", views.ServiceSettingsView.as_view(), name="service-settings"),
    path("service-customers/", customer_views.ServiceCustomerListView.as_view(), name="service-customers"),
    path(
        "service-customers/<int:id>/",
        customer_views.ServiceCustomerDetailView.as_view(),
        name="service-customer",
    ),
    path("service-types/", customer_views.ServiceTypeListView.as_view(), name="service-types"),
    path("service-types/<int:id>/", customer_views.ServiceTypeDetailView.as_view(), name="service-type"),
    path("service-jobs/", job_views.ServiceJobListView.as_view(), name="service-jobs"),
    path("service-jobs/<int:id>/", job_views.ServiceJobDetailView.as_view(), name="service-job"),
    path(
        "service-jobs/<int:id>/transition/",
        job_views.ServiceJobTransitionView.as_view(),
        name="service-job-transition",
    ),
]
