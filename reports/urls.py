from django.urls import path

from reports import views

urlpatterns = [
    path("reports/sales/", views.SalesReportView.as_view(), name="reports-sales"),
    path("reports/stock/", views.StockReportView.as_view(), name="reports-stock"),
]
