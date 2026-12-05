from django.urls import path

from customers import views

urlpatterns = [
    path("", views.CustomerListView.as_view(), name="customers"),
    path("<int:id>/", views.CustomerDetailView.as_view(), name="customer-detail"),
    path("<int:id>/sales/", views.CustomerSalesHistoryView.as_view(), name="customer-sales"),
]
