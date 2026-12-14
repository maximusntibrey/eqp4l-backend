from django.apps import AppConfig


class ShopAccountsConfig(AppConfig):
    name = "shop_accounts"
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self) -> None:
        from shop_accounts import schema  # noqa: F401  (registers the OpenAPI auth scheme)
