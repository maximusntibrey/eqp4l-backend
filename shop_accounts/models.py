"""Customer accounts for the online store (BST2.1, CR17; docs/STOREFRONT_PLAN.md section 5.2).

A store customer signs in with a phone number and an SMS code (decision 14): no password. These tables are
separate from the staff `accounts.User` table and from the in-store `customers.Customer` table: a store
customer is linked to the in-store record only after the phone number is verified (`pos_customer`).

Nothing here is ever shown to staff screens or reports with the phone number beyond what an order needs
later; audit rows name the customer by reference (SHC-000001) and never carry personal values.
"""

from django.db import models
from django.utils import timezone


class ShopCustomer(models.Model):
    phone = models.CharField(max_length=20, unique=True)  # canonical form, e.g. +233241234567
    name = models.CharField(max_length=120, blank=True, default="")
    email = models.EmailField(blank=True, default="")
    created_at = models.DateTimeField(default=timezone.now)
    # Set when the SMS code was entered: proof the person holds the number. Unverified accounts are purged.
    phone_verified_at = models.DateTimeField(null=True, blank=True)
    last_login_at = models.DateTimeField(null=True, blank=True)
    failed_attempts = models.PositiveSmallIntegerField(default=0)  # wrong codes since the last good one
    locked_until = models.DateTimeField(null=True, blank=True)
    # Linked by the verified phone number, so earlier in-store purchases can appear in "my orders" (BST3.x).
    pos_customer = models.ForeignKey(
        "customers.Customer", null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    # Deletion on request: the personal details are replaced and the row stays (orders keep their link).
    deleted_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(phone__regex=r"^\+[1-9][0-9]{7,14}$"),
                name="shop_customers_phone_canonical",
            ),
        ]
        indexes = [models.Index(fields=["phone_verified_at", "created_at"], name="shop_cust_unverified")]

    @property
    def reference(self) -> str:
        return f"SHC-{self.pk:06d}"

    # What DRF's permission and throttle classes look for on `request.user`.
    @property
    def is_authenticated(self) -> bool:
        return True

    @property
    def is_verified(self) -> bool:
        return self.phone_verified_at is not None


class ShopCode(models.Model):
    """One SMS code. Only a keyed hash is stored, never the code; one use only; a few guesses; short life."""

    customer = models.ForeignKey(ShopCustomer, on_delete=models.CASCADE, related_name="codes")
    code_hash = models.CharField(max_length=64)
    created_at = models.DateTimeField(default=timezone.now)
    expires_at = models.DateTimeField()
    attempts = models.PositiveSmallIntegerField(default=0)
    consumed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [models.Index(fields=["customer", "created_at"], name="shop_code_by_customer")]


class ShopSession(models.Model):
    """A signed-in browser: an opaque token whose SHA-256 is stored (the token itself is shown once).

    Sent as `Authorization: Customer <token>`; never a cookie of the staff session, so the two systems can
    never reach each other's endpoints."""

    customer = models.ForeignKey(ShopCustomer, on_delete=models.CASCADE, related_name="sessions")
    token_hash = models.CharField(max_length=64, unique=True)
    created_at = models.DateTimeField(default=timezone.now)
    last_seen_at = models.DateTimeField(default=timezone.now)
    expires_at = models.DateTimeField()
    revoked_at = models.DateTimeField(null=True, blank=True)


class ShopAddress(models.Model):
    """A saved address (profile). Delivery is out of scope: these only pre-fill forms."""

    customer = models.ForeignKey(ShopCustomer, on_delete=models.CASCADE, related_name="addresses")
    label = models.CharField(max_length=60, blank=True, default="")
    recipient_name = models.CharField(max_length=120)
    phone = models.CharField(max_length=20, blank=True, default="")
    line1 = models.CharField(max_length=200)
    line2 = models.CharField(max_length=200, blank=True, default="")
    city = models.CharField(max_length=100)
    region = models.CharField(max_length=100, blank=True, default="")
    is_default = models.BooleanField(default=False)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-is_default", "id"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(recipient_name__regex=r"\S") & models.Q(line1__regex=r"\S"),
                name="shop_address_not_blank",
            ),
            models.UniqueConstraint(
                fields=["customer"], condition=models.Q(is_default=True), name="shop_address_one_default"
            ),
        ]


class ShopCart(models.Model):
    """A server-side cart (BST2.2): one per signed-in customer, or a guest cart named by a secret token
    (only its
    SHA-256 is stored). It holds no stock and no price: both are read again, from the live catalogue, every
    time the cart is shown or turned into an order."""

    customer = models.OneToOneField(
        ShopCustomer, null=True, blank=True, on_delete=models.CASCADE, related_name="cart"
    )
    guest_token_hash = models.CharField(max_length=64, unique=True, null=True, blank=True)
    pickup_location = models.ForeignKey(
        "branches.Location", null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(customer__isnull=False, guest_token_hash__isnull=True)
                | models.Q(customer__isnull=True, guest_token_hash__isnull=False),
                name="shop_cart_customer_xor_guest",
            )
        ]
        indexes = [models.Index(fields=["customer", "updated_at"], name="shop_cart_stale")]


class ShopCartLine(models.Model):
    cart = models.ForeignKey(ShopCart, on_delete=models.CASCADE, related_name="lines")
    item = models.ForeignKey("inventory.Item", on_delete=models.CASCADE, related_name="+")
    quantity = models.PositiveSmallIntegerField()
    added_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["id"]
        constraints = [
            models.UniqueConstraint(fields=["cart", "item"], name="shop_cart_line_one_per_item"),
            models.CheckConstraint(condition=models.Q(quantity__gte=1), name="shop_cart_line_qty_positive"),
        ]
