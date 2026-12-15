"""Django settings. Everything environment-specific comes from env vars (django-environ)."""

from pathlib import Path

import dj_database_url
import environ
from corsheaders.defaults import default_headers

BASE_DIR = Path(__file__).resolve().parent.parent

env = environ.Env()
# A local .env is optional (git-ignored); real environments set variables directly.
environ.Env.read_env(BASE_DIR / ".env", overwrite=False)

DEBUG = env.bool("DEBUG", default=env.bool("DJANGO_DEBUG", default=False))
SECRET_KEY = env.str(
    "SECRET_KEY",
    default=env.str("DJANGO_SECRET_KEY", default="dev-only-insecure-key-change-me" if DEBUG else ""),
)
if not SECRET_KEY:
    raise RuntimeError("SECRET_KEY or DJANGO_SECRET_KEY must be set when DEBUG is false.")
ALLOWED_HOSTS = env.list(
    "ALLOWED_HOSTS",
    default=env.list("DJANGO_ALLOWED_HOSTS", default=["localhost", "127.0.0.1"]),
)

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.contenttypes",
    "django.contrib.auth",
    "django.contrib.messages",
    "django.contrib.sessions",
    "django.contrib.staticfiles",
    "rest_framework",
    "drf_spectacular",
    "corsheaders",
    "django_filters",
    # Project apps (ERD s5). `accounts` holds the custom user model.
    "accounts",
    "roles",
    "branches",
    "branch_access",
    "inventory",
    "stock_ledger",
    "warehouse",
    "transfers",
    "sales",
    "audit",
    "notifications",
    "customers",
    "reports",
    "services",
    "shop",
    "shop_accounts",
]

AUTH_USER_MODEL = "accounts.User"

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "corsheaders.middleware.CorsMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"
ASGI_APPLICATION = "config.asgi.application"
TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

DATABASES = {
    "default": dj_database_url.config(
        env="DATABASE_URL",
        default=f"sqlite:///{BASE_DIR / 'db.sqlite3'}",
        conn_max_age=env.int("DB_CONN_MAX_AGE", default=600 if not DEBUG else 60),
    )
}
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# Argon2 first; PBKDF2 stays so any hash made elsewhere can still be verified.
# OQ-13: the only password rule is a 10-character minimum.
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator", "OPTIONS": {"min_length": 10}},
]
PASSWORD_MIN_LENGTH = 10
ONE_TIME_PASSWORD_HOURS = 72  # OQ-13
LOGIN_MAX_FAILURES = 5  # per login ID and IP (OQ-13)
LOGIN_WINDOW_MINUTES = 15  # failures counted in this window; the lockout lasts as long
CSRF_FAILURE_VIEW = "config.errors.csrf_failure"

PASSWORD_HASHERS = [
    "django.contrib.auth.hashers.Argon2PasswordHasher",
    "django.contrib.auth.hashers.PBKDF2PasswordHasher",
]

# Timestamps are stored in UTC and shown in Africa/Accra. Money is GHS.
LANGUAGE_CODE = "en"
TIME_ZONE = "Africa/Accra"
USE_TZ = True
CURRENCY = "GHS"

STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
MEDIA_URL = "/media/"
MEDIA_ROOT = Path(
    env.str(
        "MEDIA_ROOT",
        default="/data/media" if not DEBUG else str(BASE_DIR / "media"),
    )
)  # item images; the host picks the disk

STORAGES = {
    "staticfiles": {
        "BACKEND": "django.contrib.staticfiles.storage.ManifestStaticFilesStorage",
    },
    "default": {
        "BACKEND": "django.core.files.storage.FileSystemStorage",
    },
}


# Secure sessions and cookies; defaults are strict whenever DEBUG is off.
SESSION_ENGINE = "django.contrib.sessions.backends.db"
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = env.str("SESSION_COOKIE_SAMESITE", default="Lax")
SESSION_COOKIE_AGE = env.int("SESSION_COOKIE_AGE", default=60 * 60 * 12)
SESSION_COOKIE_SECURE = env.bool("SESSION_COOKIE_SECURE", default=not DEBUG)
CSRF_COOKIE_SECURE = env.bool("CSRF_COOKIE_SECURE", default=not DEBUG)
CSRF_COOKIE_SAMESITE = env.str("CSRF_COOKIE_SAMESITE", default="Lax")
CSRF_TRUSTED_ORIGINS = env.list(
    "CSRF_TRUSTED_ORIGINS",
    default=env.list("DJANGO_CSRF_TRUSTED_ORIGINS", default=[]),
)
SECURE_SSL_REDIRECT = env.bool("SECURE_SSL_REDIRECT", default=not DEBUG)
SECURE_REDIRECT_EXEMPT = [r"^health/$", r"^/health/$"]  # Railway healthcheck never requires HTTPS redirect
SECURE_HSTS_SECONDS = env.int("SECURE_HSTS_SECONDS", default=0 if DEBUG else 31536000)
SECURE_HSTS_INCLUDE_SUBDOMAINS = env.bool("SECURE_HSTS_INCLUDE_SUBDOMAINS", default=not DEBUG)
SECURE_HSTS_PRELOAD = env.bool("SECURE_HSTS_PRELOAD", default=False)
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = "same-origin"
X_FRAME_OPTIONS = "DENY"
if not DEBUG or env.bool("SECURE_PROXY_SSL_HEADER_ENABLED", default=False):  # behind the host's HTTPS proxy
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")

CORS_ALLOWED_ORIGINS = env.list("CORS_ALLOWED_ORIGINS", default=[])
CORS_EXPOSE_HEADERS = ["Retry-After"]
# Every POST, PUT and PATCH sends Idempotency-Key; without it the browser preflight fails cross-site.
CORS_ALLOW_HEADERS = (*default_headers, "idempotency-key", "x-guest-cart")
CORS_ALLOW_ALL_ORIGINS = False
CORS_ALLOW_CREDENTIALS = True

# BSV1.1 (CR16): the Services module is hidden (404) until this is switched on. Default off.
SERVICES_ENABLED = env.bool("SERVICES_ENABLED", default=False)

# B14.9 (CR7): branch stock comes from warehouse assignments. A CSV opening balance AT A BRANCH has no
# warehouse source, so new ones are refused (400 on `location_id`) unless this is switched on for a
# controlled go-live load.
BRANCH_OPENING_IMPORTS_ALLOWED = env.bool("BRANCH_OPENING_IMPORTS_ALLOWED", default=False)

# B13.3: proxies in front of the app (Railway: 1) so the client address is right for lockout, throttles and
# audit,
# and the rate limits ("count/period"). A limit of 0 or an empty value is not allowed: change the number
# instead.
NUM_PROXIES = env.int("NUM_PROXIES", default=0)
THROTTLE_RATES = {
    "auth": env("THROTTLE_AUTH", default="20/min"),
    "writes": env("THROTTLE_WRITES", default="240/min"),
    "public": env("THROTTLE_PUBLIC", default="60/min"),
    # BST1.2: a request with a valid X-Api-Key (the storefront server) is counted per key at this rate
    "public_key": env("THROTTLE_PUBLIC_KEY", default="600/min"),
    "reads": env("THROTTLE_READS", default="60/min"),
    "public_miss": env(
        "THROTTLE_PUBLIC_MISS", default="10/min"
    ),  # unknown/expired/revoked share tokens (B15.2)
    # BST2.1: the customer sign-in (request a code, verify it), counted per client address
    "shop_auth": env("THROTTLE_SHOP_AUTH", default="30/hour"),
    # BST2.1/BST2.2: a signed-in customer's own endpoints, per customer
    "shop_account": env("THROTTLE_SHOP_ACCOUNT", default="120/min"),
    # BST2.2: creating guest carts, per client address
    "shop_guest_cart": env("THROTTLE_SHOP_GUEST_CART", default="20/hour"),
}

# BST2.1 (CR17): customer accounts. Phone number plus an SMS code; no password. The SMS goes through an
# adapter
# (`shop_accounts.sms`): `fake` (default, nothing leaves the machine, codes are kept in a test outbox) or
# `hubtel` (needs the owner's Hubtel keys: a gate, not wired yet). Values are the build defaults of OQ-BST2-1.
SHOP_SMS_BACKEND = env.str("SHOP_SMS_BACKEND", default="fake")
SHOP_CODE_TTL_SECONDS = env.int("SHOP_CODE_TTL_SECONDS", default=600)  # a code lives 10 minutes
SHOP_CODE_MAX_ATTEMPTS = env.int("SHOP_CODE_MAX_ATTEMPTS", default=5)  # wrong guesses per code
SHOP_CODE_RESEND_SECONDS = env.int("SHOP_CODE_RESEND_SECONDS", default=60)  # gap between two sends to a phone
SHOP_CODES_PER_HOUR = env.int("SHOP_CODES_PER_HOUR", default=5)  # sends per phone per hour
SHOP_LOCKOUT_AFTER = env.int("SHOP_LOCKOUT_AFTER", default=5)  # wrong codes in a row, then a lockout
SHOP_LOCKOUT_MINUTES = env.int("SHOP_LOCKOUT_MINUTES", default=15)
SHOP_SESSION_DAYS = env.int("SHOP_SESSION_DAYS", default=30)
SHOP_UNVERIFIED_PURGE_DAYS = env.int("SHOP_UNVERIFIED_PURGE_DAYS", default=30)

REST_FRAMEWORK = {
    "NUM_PROXIES": NUM_PROXIES,
    "DEFAULT_THROTTLE_CLASSES": ["config.throttling.WriteRateThrottle"],
    "DEFAULT_THROTTLE_RATES": THROTTLE_RATES,
    # Deny by default; views opt in. Until a one-time password is changed only /auth/* is open.
    "DEFAULT_AUTHENTICATION_CLASSES": ["accounts.authentication.SessionAuth"],
    "DEFAULT_PERMISSION_CLASSES": [
        "accounts.permissions.IsActiveAccount",
        "accounts.permissions.PasswordChangeNotRequired",
    ],
    "EXCEPTION_HANDLER": "config.errors.exception_handler",
    "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema",
    "DEFAULT_PAGINATION_CLASS": "config.pagination.StandardPagination",
    "PAGE_SIZE": 25,
    "DEFAULT_FILTER_BACKENDS": ["django_filters.rest_framework.DjangoFilterBackend"],
    "DEFAULT_RENDERER_CLASSES": ["rest_framework.renderers.JSONRenderer"],
}

SPECTACULAR_SETTINGS = {
    "TITLE": "Payless4Laptops Inventory API",
    "DESCRIPTION": "Inventory & warehouse system. The OpenAPI contract is the frontend's only link.",
    "VERSION": "1.20.0",
    "SERVE_INCLUDE_SCHEMA": False,
    "ENUM_NAME_OVERRIDES": {
        "BranchTypeEnum": "branches.models.LocationKind",
        "RoleCodeEnum": "accounts.serializers.ROLE_CHOICES",
        "ActionPermissionEnum": "roles.permissions.ACTIONS",
        "PersonPermissionEnum": "roles.constants.PERSON_PERMISSIONS",
        "UserStatusEnum": "accounts.models.UserStatus",
        "ShortfallActionEnum": "transfers.models.ResolutionAction",
        "ItemStatusEnum": "inventory.models.ItemStatus",
        "ItemStatusTargetEnum": "inventory.serializers.STATUS_TARGETS",
        "MovementTypeEnum": "stock_ledger.models.MovementType",
        "AdjustmentReasonEnum": "warehouse.models.AdjustmentReason",
        "AdjustmentCreateReasonEnum": "warehouse.views.CREATE_REASONS",
        "SaleStatusEnum": "sales.models.SaleStatus",
        "AttributeDataTypeEnum": "inventory.models.AttributeDataType",
        "UserStatusTargetEnum": "accounts.user_views.STATUS_TARGETS",
        "PriceRequestStatusEnum": "inventory.models.PriceRequestStatus",
        "ShareStatusEnum": "sales.share_views.SHARE_STATUS_CHOICES",
        "PriceWindowStatusEnum": "inventory.price_views.WINDOW_STATUS_CHOICES",
        "ServiceJobStatusEnum": "services.api_serializers.JOB_STATUS",
        "ServiceTimelineKindEnum": "services.models.TimelineKind",
        "CmsKindEnum": "shop.cms_views.KINDS",
        "CmsStatusEnum": "shop.models.CmsStatus",
        "ServicePaymentKindEnum": "services.models.PaymentKind",
    },
}

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"console": {"class": "logging.StreamHandler"}},
    "root": {"handlers": ["console"], "level": env.str("LOG_LEVEL", default="INFO")},
}

# Local-only dev seed passwords (read by manage.py seed_dev, which refuses to run when DEBUG is off).
DEV_SEED_PASSWORDS = {
    "SA": env.str("DEV_SA_0001_PASSWORD", default=""),
    "WA": env.str("DEV_WAREHOUSE_ADMIN_PASSWORD", default=""),
    "BA": env.str("DEV_BRANCH_ADMIN_PASSWORD", default=""),
    "FS": env.str("DEV_FRONT_STAFF_PASSWORD", default=""),
    "CW": env.str("DEV_CENTRAL_WAREHOUSE_PASSWORD", default=""),  # optional
    "WSA": env.str("DEV_WEBSITE_ADMIN_PASSWORD", default=""),  # optional (CR17)
}

# Customer data retention (B15.5, D17): days after the last sale before personal details are erased.
# Placeholder
# (about seven years) pending the owner and legal confirmation.
CUSTOMER_RETENTION_DAYS = env.int("CUSTOMER_RETENTION_DAYS", default=2555)

# Receipt e-mail (B15.2, O3.14). No provider is chosen yet (OQ-56): with EMAIL_HOST unset the share still
# works
# as a link and the e-mail channel reports `not_configured`; nothing is ever printed to the logs outside DEBUG
# (a link is a secret). Provider and sending domain are an owner decision.
EMAIL_HOST = env.str("EMAIL_HOST", default="")
EMAIL_PORT = env.int("EMAIL_PORT", default=587)
EMAIL_HOST_USER = env.str("EMAIL_HOST_USER", default="")
EMAIL_HOST_PASSWORD = env.str("EMAIL_HOST_PASSWORD", default="")
EMAIL_USE_TLS = env.bool("EMAIL_USE_TLS", default=True)
EMAIL_TIMEOUT = 10
DEFAULT_FROM_EMAIL = env.str("DEFAULT_FROM_EMAIL", default="receipts@localhost")
EMAIL_BACKEND = env.str(
    "EMAIL_BACKEND",
    default="django.core.mail.backends.smtp.EmailBackend"
    if EMAIL_HOST
    else "django.core.mail.backends.console.EmailBackend",
)
EMAIL_CONFIGURED = bool(EMAIL_HOST) or DEBUG
# Where the customer opens a shared receipt (the frontend public page); empty = the API path is returned.
RECEIPT_LINK_BASE = env.str("RECEIPT_LINK_BASE", default="")
RECEIPT_SHARE_DEFAULT_HOURS = 72
RECEIPT_SHARE_MAX_HOURS = 24 * 30

# What error monitoring may collect (X15.1): no user details, no local variables, no cookies, no request
# bodies
# (a body can hold a customer's name and phone). Kept as a constant so a test can prove the setting.
SENTRY_DATA_COLLECTION = {
    "user_info": False,
    "stack_frame_variables": False,
    "cookies": {"mode": "off"},
    "http_bodies": [],
}

# Error monitoring is on only when a DSN is configured.
SENTRY_DSN = env.str("SENTRY_DSN", default="")
if SENTRY_DSN:
    import sentry_sdk

    sentry_sdk.init(
        dsn=SENTRY_DSN,
        environment=env.str("SENTRY_ENVIRONMENT", default="local"),
        # sentry-sdk 3.x dropped include_local_variables/send_default_pii (init raises "Unknown option"); the
        # data_collection option replaces them. Locals may hold passwords or one-time passwords.
        data_collection=SENTRY_DATA_COLLECTION,  # type: ignore[arg-type]
    )

# B17.1: an in-transit assignment or transfer older than this many hours triggers one reminder.
DISPATCH_OVERDUE_HOURS = env.int("DISPATCH_OVERDUE_HOURS", default=48)
