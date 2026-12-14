from django.urls import path

from shop_accounts import cart_views, views

urlpatterns = [
    path("shop/auth/request-code/", views.RequestCodeView.as_view(), name="shop-request-code"),
    path("shop/auth/verify-code/", views.VerifyCodeView.as_view(), name="shop-verify-code"),
    path("shop/auth/logout/", views.SignOutView.as_view(), name="shop-logout"),
    path("shop/me/", views.MeView.as_view(), name="shop-me"),
    path("shop/me/delete/", views.DeleteAccountView.as_view(), name="shop-me-delete"),
    path("shop/me/export/", views.ExportView.as_view(), name="shop-me-export"),
    path("shop/me/addresses/", views.AddressListView.as_view(), name="shop-addresses"),
    path("shop/me/addresses/<int:id>/", views.AddressDetailView.as_view(), name="shop-address"),
    path("shop/guest-carts/", cart_views.GuestCartCreateView.as_view(), name="shop-guest-cart"),
    path("shop/cart/", cart_views.CartView.as_view(), name="shop-cart"),
    path("shop/cart/merge/", cart_views.CartMergeView.as_view(), name="shop-cart-merge"),
    path("shop/cart/lines/<int:item_id>/", cart_views.CartLineView.as_view(), name="shop-cart-line"),
]
