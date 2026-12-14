from django.urls import path

from warehouse import branch_views, views

urlpatterns = [
    path("goods-receipts/", views.GoodsReceiptListCreateView.as_view(), name="goods-receipts"),
    path("goods-receipts/<int:id>/", views.GoodsReceiptDetailView.as_view(), name="goods-receipt-detail"),
    path("warehouse/summary/", views.WarehouseSummaryView.as_view(), name="warehouse-summary"),
    path("stock-adjustments/", views.AdjustmentListCreateView.as_view(), name="stock-adjustments"),
    path("stock-adjustments/<int:id>/", views.AdjustmentDetailView.as_view(), name="stock-adjustment-detail"),
    path("branch-adjustments/", branch_views.RequestListCreateView.as_view(), name="branch-adjustments"),
    path("branch-adjustments/<int:id>/", branch_views.RequestDetailView.as_view(), name="branch-adjustment"),
    path(
        "branch-adjustments/<int:id>/decision/",
        branch_views.RequestDecisionView.as_view(),
        name="branch-adjustment-decision",
    ),
]
