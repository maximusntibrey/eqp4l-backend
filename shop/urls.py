from django.urls import path

from shop import admin_views, public_views, store_settings_views
from shop.cms_urls import urlpatterns as cms_urlpatterns

urlpatterns = [
    path("public/categories/", public_views.PublicCategoryListView.as_view(), name="public-categories"),
    path("public/branches/", public_views.PublicBranchListView.as_view(), name="public-branches"),
    path(
        "public/items/by-slug/<slug:slug>/",
        public_views.PublicItemBySlugView.as_view(),
        name="public-item-by-slug",
    ),
    path("public/items/<int:id>/", public_views.PublicItemDetailView.as_view(), name="public-item"),
    path("online-items/", admin_views.OnlineItemListView.as_view(), name="online-items"),
    path("online-items/<int:id>/", admin_views.OnlineItemDetailView.as_view(), name="online-item"),
    path("store-settings/", store_settings_views.StoreSettingsView.as_view(), name="store-settings"),
    path(
        "store-settings/branches/",
        store_settings_views.BranchStoreSettingsListView.as_view(),
        name="store-settings-branches",
    ),
    path(
        "store-settings/branches/<int:location_id>/",
        store_settings_views.BranchStoreSettingsDetailView.as_view(),
        name="store-settings-branch",
    ),
    path("api-keys/", admin_views.ApiKeyListView.as_view(), name="api-keys"),
    path("api-keys/<int:id>/revoke/", admin_views.ApiKeyRevokeView.as_view(), name="api-key-revoke"),
]

urlpatterns += cms_urlpatterns
