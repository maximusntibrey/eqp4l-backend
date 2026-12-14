from django.urls import path

from services import (
    customer_views,
    event_views,
    job_views,
    part_views,
    payment_views,
    quote_views,
    views,
)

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
    path("service-jobs/<int:id>/quotes/", quote_views.QuoteListView.as_view(), name="service-quotes"),
    path(
        "service-jobs/<int:id>/quotes/<int:revision>/",
        quote_views.QuoteDetailView.as_view(),
        name="service-quote",
    ),
    path(
        "service-jobs/<int:id>/quotes/<int:revision>/issue/",
        quote_views.QuoteIssueView.as_view(),
        name="service-quote-issue",
    ),
    path(
        "service-jobs/<int:id>/quotes/<int:revision>/approve/",
        quote_views.QuoteApproveView.as_view(),
        name="service-quote-approve",
    ),
    path(
        "service-jobs/<int:id>/quotes/<int:revision>/decline/",
        quote_views.QuoteDeclineView.as_view(),
        name="service-quote-decline",
    ),
    path("service-jobs/<int:id>/parts/", part_views.PartListView.as_view(), name="service-parts"),
    path(
        "service-jobs/<int:id>/parts/<int:part_id>/return/",
        part_views.PartReturnView.as_view(),
        name="service-part-return",
    ),
    path(
        "service-jobs/<int:id>/parts/<int:part_id>/write-off/",
        part_views.PartWriteOffView.as_view(),
        name="service-part-write-off",
    ),
    path("service-jobs/<int:id>/payments/", payment_views.PaymentListView.as_view(), name="service-payments"),
    path(
        "service-jobs/<int:id>/payments/<int:payment_id>/reverse/",
        payment_views.PaymentReverseView.as_view(),
        name="service-payment-reverse",
    ),
    path(
        "service-jobs/<int:id>/payments/<int:payment_id>/receipt/",
        payment_views.PaymentReceiptView.as_view(),
        name="service-payment-receipt",
    ),
    path(
        "service-jobs/<int:id>/intake-receipt/",
        payment_views.IntakeReceiptView.as_view(),
        name="service-job-intake-receipt",
    ),
    path("service-jobs/<int:id>/events/", event_views.JobEventsView.as_view(), name="service-job-events"),
]
