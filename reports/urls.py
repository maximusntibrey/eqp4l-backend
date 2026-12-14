from django.urls import path

from reports import history_views, views

urlpatterns = [
    path("reports/sales/", views.SalesReportView.as_view(), name="reports-sales"),
    path("reports/stock/", views.StockReportView.as_view(), name="reports-stock"),
    path("report-history/", history_views.ReportHistoryListView.as_view(), name="report-history"),
    path(
        "report-history/<int:id>/download/",
        history_views.ReportHistoryDownloadView.as_view(),
        name="report-history-download",
    ),
]
