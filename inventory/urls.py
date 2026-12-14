from django.urls import path

from inventory import category_views, image_views, import_views, price_views, public_views, stock_views, views

urlpatterns = [
    path("public/items/", public_views.PublicItemListView.as_view(), name="public-items"),
    path("categories/", category_views.CategoryManageListView.as_view(), name="categories"),
    path("categories/reorder/", category_views.CategoryReorderView.as_view(), name="categories-reorder"),
    path("categories/<int:id>/", category_views.CategoryManageDetailView.as_view(), name="category-detail"),
    path(
        "categories/<int:id>/attributes/",
        category_views.AttributeListCreateView.as_view(),
        name="category-attributes",
    ),
    path(
        "categories/<int:id>/attributes/reorder/",
        category_views.AttributeReorderView.as_view(),
        name="category-attributes-reorder",
    ),
    path(
        "categories/<int:id>/attributes/<int:attribute_id>/",
        category_views.AttributeDetailView.as_view(),
        name="category-attribute-detail",
    ),
    path("item-imports/", import_views.ItemImportView.as_view(), name="item-imports"),
    path("item-imports/review/", import_views.ItemImportReviewView.as_view(), name="item-imports-review"),
    path("item-imports/confirm/", import_views.ItemImportConfirmView.as_view(), name="item-imports-confirm"),
    path("items/", views.ItemListCreateView.as_view(), name="items"),
    path("costed-items/", views.CostedItemListView.as_view(), name="costed-items"),
    path("costed-items/<int:id>/", views.CostedItemDetailView.as_view(), name="costed-item-detail"),
    path("items/bulk-minimum/", price_views.BulkMinimumView.as_view(), name="items-bulk-minimum"),
    path(
        "items/missing-minimum/", price_views.MissingMinimumListView.as_view(), name="items-missing-minimum"
    ),
    path("items/<int:id>/", views.ItemDetailView.as_view(), name="item-detail"),
    path("items/<int:id>/status/", views.ItemStatusView.as_view(), name="item-status"),
    path("items/<int:id>/images/", image_views.ItemImagesView.as_view(), name="item-images"),
    path("items/<int:id>/images/order/", image_views.ItemImageOrderView.as_view(), name="item-images-order"),
    path(
        "items/<int:id>/images/<int:image_id>/",
        image_views.ItemImageDetailView.as_view(),
        name="item-image-detail",
    ),
    path("items/<int:id>/image/", views.ItemImageView.as_view(), name="item-image"),
    path("items/<int:id>/branch-availability/", stock_views.BranchAvailabilityView.as_view()),
    path(
        "items/<int:id>/price-overrides/",
        price_views.BranchOverrideListView.as_view(),
        name="price-overrides",
    ),
    path("price-requests/", price_views.PriceRequestListCreateView.as_view(), name="price-requests"),
    path(
        "price-requests/<int:id>/withdraw/",
        price_views.PriceRequestWithdrawView.as_view(),
        name="price-request-withdraw",
    ),
    path(
        "price-requests/<int:id>/approve/",
        price_views.PriceRequestApproveView.as_view(),
        name="price-request-approve",
    ),
    path(
        "price-requests/<int:id>/reject/",
        price_views.PriceRequestRejectView.as_view(),
        name="price-request-reject",
    ),
    path("items/<int:id>/price-windows/", price_views.PriceWindowListView.as_view(), name="price-windows"),
    path(
        "items/<int:id>/price-windows/<int:window_id>/",
        price_views.PriceWindowDetailView.as_view(),
        name="price-window-detail",
    ),
    path(
        "items/<int:id>/price-overrides/<int:branch_id>/",
        price_views.BranchOverrideDetailView.as_view(),
        name="price-override-detail",
    ),
    path("stock/movements/", stock_views.StockMovementListView.as_view(), name="stock-movements"),
    path(
        "stock/branch-reconciliation/",
        stock_views.BranchReconciliationView.as_view(),
        name="stock-branch-reconciliation",
    ),
    path("stock/", stock_views.StockListView.as_view(), name="stock"),
    path("costed-stock/", stock_views.CostedStockListView.as_view(), name="costed-stock"),
]
