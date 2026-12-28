import logging
import os
import re
import threading
import traceback
from pathlib import Path

import pymysql
from django.core.exceptions import ImproperlyConfigured
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR.parent / ".env")
env = os.environ.get
DEBUG = env("DEBUG") == "1"
DEMO_LOGIN = DEBUG and env("DEMO_LOGIN") == "1"
SECRET_KEY = env("SECRET_KEY", "development-only" if DEBUG else "")
if not SECRET_KEY:
    raise ImproperlyConfigured("Set SECRET_KEY")
ALLOWED_HOSTS = [
    h.strip()
    for h in env("ALLOWED_HOSTS", "localhost,127.0.0.1").split(",")
    if h.strip()
]
INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "rest_framework",
    "allauth",
    "allauth.account",
    "allauth.socialaccount",
    "apps.accounts",
    "apps.projects",
    "apps.assets",
    "apps.releases",
    "apps.studio",
    "apps.catalog",
    "apps.finance",
    "apps.compiler",
    "apps.billing",
    "apps.ai_push",
    "apps.agent",
]
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "allauth.account.middleware.AccountMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "config.api.request_context",
]
ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"
ASGI_APPLICATION = "config.asgi.application"
DIST = BASE_DIR.parent / "frontend/dist"
TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [DIST],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ]
        },
    }
]
STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STATICFILES_DIRS = [("assets", DIST / "assets")] if (DIST / "assets").exists() else []
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
if DEBUG and env("DB_ENGINE") == "sqlite":
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": BASE_DIR / "dev.sqlite3",
        }
    }
else:
    pymysql.install_as_MySQLdb()
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.mysql",
            "NAME": env("MYSQLDATABASE", "coowatch"),
            "USER": env("MYSQLUSER", "coowatch"),
            "PASSWORD": env("MYSQLPASSWORD", ""),
            "HOST": env("MYSQLHOST", "127.0.0.1"),
            "PORT": env("MYSQLPORT", "3306"),
            "OPTIONS": {
                "charset": "utf8mb4",
                "isolation_level": "read committed",
                "init_command": "SET sql_mode='STRICT_TRANS_TABLES,NO_ENGINE_SUBSTITUTION'",
            },
            "TEST": {"CHARSET": "utf8mb4", "COLLATION": "utf8mb4_0900_as_cs"},
        }
    }
LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_TZ = True
AUTH_USER_MODEL = "accounts.User"
SOCIALACCOUNT_ONLY = True
SOCIALACCOUNT_EMAIL_AUTHENTICATION = False
SOCIALACCOUNT_EMAIL_AUTHENTICATION_AUTO_CONNECT = False
SOCIALACCOUNT_STORE_TOKENS = False
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
SESSION_COOKIE_SECURE = CSRF_COOKIE_SECURE = not DEBUG
SECURE_SSL_REDIRECT = not DEBUG
SECURE_REDIRECT_EXEMPT = [r"^healthz$"]
SECURE_REFERRER_POLICY = "same-origin"
if env("TRUST_HTTPS_PROXY") == "1":
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
if _csrf_origins := [
    o.strip() for o in env("CSRF_TRUSTED_ORIGINS", "").split(",") if o.strip()
]:
    CSRF_TRUSTED_ORIGINS = _csrf_origins
REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": [
        "rest_framework.authentication.SessionAuthentication"
    ],
    "DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.IsAuthenticated"],
    "DEFAULT_RENDERER_CLASSES": ["rest_framework.renderers.JSONRenderer"],
    "EXCEPTION_HANDLER": "config.api.error_response",
}
CSRF_FAILURE_VIEW = "config.api.csrf_failure"
PRIVATE_ROOT = BASE_DIR / "private"
S3_BUCKET = env("S3_BUCKET", "")
S3_ENDPOINT = env("S3_ENDPOINT")
S3_REGION = env("S3_REGION", "auto")
PLATFORM_DEFAULTS = {
    "huawei": "1",
    "apple": "1",
    "wearos": "1",
    "garmin": "1",
}
PILOT_ENABLED = {
    p
    for p, default in PLATFORM_DEFAULTS.items()
    if env(p.upper() + "_ENABLED", default) == "1"
}
OAUTH = {
    p: {
        "id": env(p.upper() + "_CLIENT_ID"),
        "secret": env(p.upper() + "_CLIENT_SECRET"),
    }
    for p in ("google", "github", "apple")
}
OAUTH["apple"].update(
    team=env("APPLE_TEAM_ID"),
    kid=env("APPLE_KEY_ID"),
    secret=env("APPLE_PRIVATE_KEY", "").replace("\\n", "\n"),
)


class StripQueryStringFilter(logging.Filter):
    _pattern = re.compile(r"\?[^\s\"'<>]+")

    @classmethod
    def _clean(cls, value):
        return cls._pattern.sub("", value) if isinstance(value, str) else value

    def filter(self, record):
        record.msg = self._clean(record.msg)
        if isinstance(record.args, tuple):
            record.args = tuple(self._clean(arg) for arg in record.args)
        elif isinstance(record.args, dict):
            record.args = {k: self._clean(v) for k, v in record.args.items()}
        elif isinstance(record.args, str):
            record.args = self._clean(record.args)
        if record.exc_info and not record.exc_text:
            record.exc_text = "".join(
                traceback.format_exception(*record.exc_info)
            ).rstrip()
        if isinstance(record.exc_text, str):
            record.exc_text = self._clean(record.exc_text)
        return True


class SecretRedactionFilter(logging.Filter):
    _SIGNING_SECRET_SETTINGS = (
        "WEAROS_DEBUG_KEYSTORE_B64",
        "WEAROS_DEBUG_KEYSTORE_PASS",
        "WEAROS_DEBUG_KEY_ALIAS",
        "WEAROS_DEBUG_KEY_PASS",
        "WEAROS_STORE_KEYSTORE_B64",
        "WEAROS_STORE_KEYSTORE_PASS",
        "WEAROS_STORE_KEY_ALIAS",
        "WEAROS_STORE_KEY_PASS",
        "WEAROS_PUSH_WF_KEYSTORE_B64",
        "WEAROS_PUSH_WF_KEYSTORE_PASS",
        "WEAROS_PUSH_WF_KEY_ALIAS",
        "WEAROS_PUSH_WF_KEY_PASS",
        "GARMIN_DEBUG_KEY_DER_B64",
        "GARMIN_DEVELOPER_KEY_DER_B64",
    )
    _SECRET_SETTINGS = (
        *_SIGNING_SECRET_SETTINGS,
        "IMAGE_API_KEY",
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "GOOGLE_API_KEY",
        "PUSH_DELIVERY_API_KEY",
        "GOOGLE_PLAY_SERVICE_ACCOUNT_JSON_B64",
        "GOOGLE_PLAY_RTDN_TOKEN",
    )
    _local = threading.local()
    _cache_lock = threading.Lock()
    _kms_cache = {}

    @classmethod
    def _read_setting_or_env(cls, django_settings, name):
        val = getattr(django_settings, name, None)
        if isinstance(val, str):
            if val:
                return val
            return os.environ.get(name, "")
        if val is not None:
            return str(val)
        return os.environ.get(name, "")

    @classmethod
    def _ciphertext_settings(cls, django_settings):
        items = []
        for name in cls._SIGNING_SECRET_SETTINGS:
            candidates = [f"{name}_KMS_CIPHERTEXT_B64"]
            if name.endswith("_B64"):
                candidates.append(f"{name[:-4]}_KMS_CIPHERTEXT_B64")
            for cname in candidates:
                cval = cls._read_setting_or_env(django_settings, cname)
                if cval:
                    items.append((cname, cval))
        return tuple(items)

    @classmethod
    def _kms_resolved_secrets(cls, django_settings, ciphertext_items):
        backend = (
            cls._read_setting_or_env(django_settings, "SIGNING_SECRET_BACKEND") or "env"
        ).strip().lower()
        if backend != "kms":
            return ()
        provider = (
            cls._read_setting_or_env(django_settings, "SIGNING_SECRET_PROVIDER") or ""
        ).strip()
        if getattr(cls._local, "resolving", False):
            return ()
        cache_key = (backend, provider, ciphertext_items)
        with cls._cache_lock:
            cached = cls._kms_cache.get(cache_key)
        if cached is not None:
            return cached
        cls._local.resolving = True
        try:
            from apps.compiler.keys import all_configured_signing_secrets

            resolved = all_configured_signing_secrets()
        except Exception:
            resolved = ()
        finally:
            cls._local.resolving = False
        with cls._cache_lock:
            if len(cls._kms_cache) >= 32:
                cls._kms_cache.clear()
            cls._kms_cache[cache_key] = resolved
        return resolved

    @classmethod
    def _secrets(cls):
        from django.conf import settings as django_settings

        if not django_settings.configured:
            return ()
        values = set()
        for name in cls._SECRET_SETTINGS:
            val = cls._read_setting_or_env(django_settings, name)
            if isinstance(val, str) and len(val) >= 4:
                values.add(val)
                if len(val.strip()) >= 4:
                    values.add(val.strip())
        ciphertext_items = cls._ciphertext_settings(django_settings)
        for _, cval in ciphertext_items:
            if isinstance(cval, str) and len(cval) >= 4:
                values.add(cval)
                if len(cval.strip()) >= 4:
                    values.add(cval.strip())
        for kval in cls._kms_resolved_secrets(django_settings, ciphertext_items):
            if isinstance(kval, str) and len(kval) >= 4:
                values.add(kval)
        return tuple(sorted(values, key=len, reverse=True))

    @staticmethod
    def _redact(value, secrets):
        if not isinstance(value, str):
            return value
        for secret in secrets:
            if secret in value:
                value = value.replace(secret, "***")
        return value

    def filter(self, record):
        secrets = self._secrets()
        if not secrets:
            return True
        record.msg = self._redact(record.msg, secrets)
        if isinstance(record.args, tuple):
            record.args = tuple(self._redact(arg, secrets) for arg in record.args)
        elif isinstance(record.args, dict):
            record.args = {
                k: self._redact(v, secrets) for k, v in record.args.items()
            }
        elif isinstance(record.args, str):
            record.args = self._redact(record.args, secrets)
        if record.exc_info and not record.exc_text:
            record.exc_text = "".join(
                traceback.format_exception(*record.exc_info)
            ).rstrip()
        if isinstance(record.exc_text, str):
            record.exc_text = self._redact(record.exc_text, secrets)
        return True


# Strip OAuth callback query parameters while preserving 500 error tracebacks.
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "filters": {
        "strip_query": {"()": StripQueryStringFilter},
        "redact_secrets": {"()": SecretRedactionFilter},
    },
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "filters": ["strip_query", "redact_secrets"],
        },
    },
    "root": {
        "handlers": ["console"],
        "level": "WARNING",
        "filters": ["strip_query", "redact_secrets"],
    },
    "loggers": {
        "apps": {
            "handlers": ["console"],
            "level": "WARNING",
            "filters": ["strip_query", "redact_secrets"],
            "propagate": False,
        },
        "django.server": {
            "handlers": ["console"],
            "level": "WARNING",
            "filters": ["strip_query", "redact_secrets"],
            "propagate": False,
        },
        "django.request": {
            "handlers": ["console"],
            "level": "ERROR",
            "filters": ["strip_query", "redact_secrets"],
            "propagate": False,
        },
    },
}
ACCOUNT_EMAIL_VERIFICATION = "none"
IMAGE_GATEWAY = env("IMAGE_GATEWAY", "")
IMAGE_API_KEY = env("IMAGE_API_KEY", "")
IMAGE_MODEL = (
    env("IMAGE_MODEL", "coowatch-pilot") if IMAGE_GATEWAY else "local-tides-v1"
)
IMAGE_DAILY_LIMIT = int(env("IMAGE_DAILY_LIMIT", "20"))

COMPILER_ENABLED = env("COMPILER_ENABLED", "0") == "1"
COMPILER_TEST_DOUBLES = DEBUG and env("COMPILER_TEST_DOUBLES", "0") == "1"
COMPILER_VERSION = env("COMPILER_VERSION", "wff-ciq-phase8-v1")
COMPILER_TIMEOUT_SECONDS = int(env("COMPILER_TIMEOUT_SECONDS", "90"))
COMPILER_JAVA_XMX = env("COMPILER_JAVA_XMX", "1024m")
ANDROID_AAPT2_BIN = env("ANDROID_AAPT2_BIN", "aapt2")
ANDROID_ZIPALIGN_BIN = env("ANDROID_ZIPALIGN_BIN", "zipalign")
ANDROID_APKSIGNER_BIN = env("ANDROID_APKSIGNER_BIN", "apksigner")
ANDROID_JARSIGNER_BIN = env("ANDROID_JARSIGNER_BIN", "jarsigner")
ANDROID_KEYTOOL_BIN = env("ANDROID_KEYTOOL_BIN", "keytool")
ANDROID_JAR_PATH = env(
    "ANDROID_JAR_PATH", "/opt/android-sdk/platforms/android-34/android.jar"
)
ANDROID_BUNDLETOOL_JAR = env("ANDROID_BUNDLETOOL_JAR", "/opt/toolchain/bundletool.jar")
ANDROID_VALIDATOR_PUSH_JAR = env(
    "ANDROID_VALIDATOR_PUSH_JAR", "/opt/toolchain/validator-push-cli.jar"
)
ANDROID_MIN_SDK = int(env("ANDROID_MIN_SDK", "33"))
ANDROID_PUSH_MIN_SDK = int(env("ANDROID_PUSH_MIN_SDK", "36"))
SIGNING_SECRET_BACKEND = env("SIGNING_SECRET_BACKEND", "env")
SIGNING_SECRET_PROVIDER = env("SIGNING_SECRET_PROVIDER", "")
WEAROS_WFF_VERSION = env("WEAROS_WFF_VERSION", "2")
WEAROS_PACKAGE_PREFIX = env("WEAROS_PACKAGE_PREFIX", "com.coowatch.watchface")
WEAROS_HOST_PACKAGE = env("WEAROS_HOST_PACKAGE", "com.coowatch.push")
WEAROS_DEBUG_KEYSTORE_B64 = env("WEAROS_DEBUG_KEYSTORE_B64", "")
WEAROS_DEBUG_KEYSTORE_PASS = env("WEAROS_DEBUG_KEYSTORE_PASS", "")
WEAROS_DEBUG_KEY_ALIAS = env("WEAROS_DEBUG_KEY_ALIAS", "")
WEAROS_DEBUG_KEY_PASS = env("WEAROS_DEBUG_KEY_PASS", "")
WEAROS_STORE_KEYSTORE_B64 = env("WEAROS_STORE_KEYSTORE_B64", "")
WEAROS_STORE_KEYSTORE_PASS = env("WEAROS_STORE_KEYSTORE_PASS", "")
WEAROS_STORE_KEY_ALIAS = env("WEAROS_STORE_KEY_ALIAS", "")
WEAROS_STORE_KEY_PASS = env("WEAROS_STORE_KEY_PASS", "")
WEAROS_PUSH_WF_KEYSTORE_B64 = env("WEAROS_PUSH_WF_KEYSTORE_B64", "")
WEAROS_PUSH_WF_KEYSTORE_PASS = env("WEAROS_PUSH_WF_KEYSTORE_PASS", "")
WEAROS_PUSH_WF_KEY_ALIAS = env("WEAROS_PUSH_WF_KEY_ALIAS", "")
WEAROS_PUSH_WF_KEY_PASS = env("WEAROS_PUSH_WF_KEY_PASS", "")
CIQ_SDK_DIR = env("CIQ_SDK_DIR", "/var/cache/coowatch-toolchain/ciq-sdk")
GARMIN_MONKEYBRAINS_JAR = env(
    "GARMIN_MONKEYBRAINS_JAR",
    str(Path(CIQ_SDK_DIR) / "bin" / "monkeybrains.jar"),
)
GARMIN_DEBUG_KEY_DER_B64 = env("GARMIN_DEBUG_KEY_DER_B64", "")
GARMIN_DEVELOPER_KEY_DER_B64 = env("GARMIN_DEVELOPER_KEY_DER_B64", "")

GOOGLE_PLAY_BILLING_BACKEND = env(
    "GOOGLE_PLAY_BILLING_BACKEND",
    "local" if DEBUG else "google_play",
)
GOOGLE_PLAY_PACKAGE_NAME = env("GOOGLE_PLAY_PACKAGE_NAME", WEAROS_HOST_PACKAGE)
GOOGLE_PLAY_SERVICE_ACCOUNT_JSON_B64 = env("GOOGLE_PLAY_SERVICE_ACCOUNT_JSON_B64", "")
GOOGLE_PLAY_SERVICE_FEE_BPS = int(env("GOOGLE_PLAY_SERVICE_FEE_BPS", "1500"))
GOOGLE_PLAY_RTDN_TOKEN = env("GOOGLE_PLAY_RTDN_TOKEN", "")
GOOGLE_PLAY_RTDN_AUDIENCE = env("GOOGLE_PLAY_RTDN_AUDIENCE", "")
GOOGLE_PLAY_RTDN_SERVICE_ACCOUNT = env("GOOGLE_PLAY_RTDN_SERVICE_ACCOUNT", "")
GOOGLE_PLAY_LOCAL_FIXTURES = env("GOOGLE_PLAY_LOCAL_FIXTURES", "")

AI_PUSH_TARGET_LATENCY_MS = int(env("AI_PUSH_TARGET_LATENCY_MS", "10000"))
AI_PUSH_DAILY_LIMIT = int(env("AI_PUSH_DAILY_LIMIT", "20"))
AI_PUSH_REQUIRE_SUBSCRIPTION = env("AI_PUSH_REQUIRE_SUBSCRIPTION", "0") == "1"
AI_PUSH_IMAGE_TIMEOUT_SECONDS = int(env("AI_PUSH_IMAGE_TIMEOUT_SECONDS", "4"))
AI_PUSH_DISPATCH_TIMEOUT_SECONDS = int(env("AI_PUSH_DISPATCH_TIMEOUT_SECONDS", "2"))

PUSH_DELIVERY_ENDPOINT = env("PUSH_DELIVERY_ENDPOINT", "")
PUSH_DELIVERY_API_KEY = env("PUSH_DELIVERY_API_KEY", "")
PUSH_DELIVERY_BACKEND = env(
    "PUSH_DELIVERY_BACKEND",
    "local" if (DEBUG or not PUSH_DELIVERY_ENDPOINT) else "webhook",
)

MOBILE_AUTH_TEST_DOUBLES = DEBUG and env("MOBILE_AUTH_TEST_DOUBLES", "0") == "1"
MOBILE_GOOGLE_CLIENT_IDS = [
    c.strip()
    for c in env("MOBILE_GOOGLE_CLIENT_IDS", env("GOOGLE_CLIENT_ID", "")).split(",")
    if c.strip()
]
MOBILE_AUTH_BACKEND = env(
    "MOBILE_AUTH_BACKEND",
    "local"
    if (MOBILE_AUTH_TEST_DOUBLES or (DEBUG and not MOBILE_GOOGLE_CLIENT_IDS))
    else "google",
)
