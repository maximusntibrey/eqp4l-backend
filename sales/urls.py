from django.urls import path

from sales import public_views, share_views, views

urlpatterns = [
    path("sales/", views.SaleListCreateView.as_view(), name="sales"),
    path("sales/<int:id>/", views.SaleDetailView.as_view(), name="sale-detail"),
    path("sales/<int:id>/receipts/", views.SaleReceiptsView.as_view(), name="sale-receipts"),
    path("receipts/<str:number>/pdf/", views.ReceiptPdfView.as_view(), name="receipt-pdf"),
    path(
        "receipts/<str:number>/shares/",
        share_views.ReceiptShareListCreateView.as_view(),
        name="receipt-shares",
    ),
    path(
        "receipts/<str:number>/shares/<int:id>/revoke/",
        share_views.ReceiptShareRevokeView.as_view(),
        name="receipt-share-revoke",
    ),
    path("public/receipts/<str:token>/", public_views.PublicReceiptView.as_view(), name="public-receipt"),
    path(
        "public/receipts/<str:token>/pdf/",
        public_views.PublicReceiptPdfView.as_view(),
        name="public-receipt-pdf",
    ),
    path("sales/<int:id>/cancel/", views.SaleCancelView.as_view(), name="sale-cancel"),
    path("costed-sales/", views.CostedSaleListView.as_view(), name="costed-sales"),
    path("costed-sales/<int:id>/", views.CostedSaleDetailView.as_view(), name="costed-sale-detail"),
]
