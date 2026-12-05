from django.urls import path

from warehouse import views

urlpatterns = [
    path("goods-receipts/", views.GoodsReceiptListCreateView.as_view(), name="goods-receipts"),
    path("goods-receipts/<int:id>/", views.GoodsReceiptDetailView.as_view(), name="goods-receipt-detail"),
    path("warehouse/summary/", views.WarehouseSummaryView.as_view(), name="warehouse-summary"),
    path("stock-adjustments/", views.AdjustmentListCreateView.as_view(), name="stock-adjustments"),
    path("stock-adjustments/<int:id>/", views.AdjustmentDetailView.as_view(), name="stock-adjustment-detail"),
]
