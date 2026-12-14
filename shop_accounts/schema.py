"""Describes the customer token in the generated OpenAPI document (contract: shopCustomerAuth)."""

from typing import Any

from drf_spectacular.extensions import OpenApiAuthenticationExtension


class ShopCustomerAuthScheme(OpenApiAuthenticationExtension):
    target_class = "shop_accounts.auth.ShopCustomerAuthentication"
    name = "shopCustomerAuth"

    def get_security_definition(self, auto_schema: Any) -> dict[str, str]:
        return {
            "type": "apiKey",
            "in": "header",
            "name": "Authorization",
            "description": "`Customer <token>`: the token returned by the verify-code step.",
        }
