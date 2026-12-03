import os
import secrets
from pathlib import Path
from urllib.parse import unquote, urlsplit
from zoneinfo import ZoneInfo

from django.core.exceptions import ImproperlyConfigured

BASE_DIR = Path(__file__).resolve().parent.parent
DEMO = os.environ.get("FLEET_DEMO") == "1"
DEBUG = False
SECRET_KEY = os.environ.get("FLEET_SECRET_KEY") or (secrets.token_urlsafe(64) if DEMO else None)
if not SECRET_KEY:
    raise ImproperlyConfigured("Set FLEET_SECRET_KEY or explicitly enable FLEET_DEMO for local testing.")

ALLOWED_HOSTS = os.environ.get("FLEET_ALLOWED_HOSTS", "localhost,127.0.0.1").split(",")
CSRF_TRUSTED_ORIGINS = [value for value in os.environ.get("FLEET_TRUSTED_ORIGINS", "").split(",") if value]
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https") if os.environ.get("FLEET_TRUST_PROXY") == "1" else None
SECURE_SSL_REDIRECT = not DEMO
SECURE_HSTS_SECONDS = 0 if DEMO else 31536000
SESSION_COOKIE_SECURE = CSRF_COOKIE_SECURE = not DEMO or os.environ.get("FLEET_DEMO_TLS") == "1"
SESSION_COOKIE_AGE = 12 * 60 * 60
SESSION_COOKIE_HTTPONLY = CSRF_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = CSRF_COOKIE_SAMESITE = "Lax"
SECURE_REFERRER_POLICY = "same-origin"
X_FRAME_OPTIONS = "DENY"

INSTALLED_APPS = [
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "operations",
]
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "operations.http.SecurityHeaders",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]
ROOT_URLCONF = "fleet.urls"
WSGI_APPLICATION = "fleet.wsgi.application"
TEMPLATES = [{
    "BACKEND": "django.template.backends.django.DjangoTemplates",
    "DIRS": [BASE_DIR / "templates"],
    "APP_DIRS": True,
    "OPTIONS": {"context_processors": [
        "django.template.context_processors.request",
        "django.contrib.auth.context_processors.auth",
        "django.contrib.messages.context_processors.messages",
    ]},
}]
RUNTIME = Path(os.environ.get("FLEET_RUNTIME_DIR", str(BASE_DIR / ".runtime"))).resolve()
RUNTIME.mkdir(mode=0o700, parents=True, exist_ok=True)
database_url = os.environ.get("DATABASE_URL")
if database_url:
    database = urlsplit(database_url)
    if database.scheme not in ("postgres", "postgresql") or not database.path.strip("/"):
        raise ImproperlyConfigured("DATABASE_URL must be a PostgreSQL connection URL with a database name.")
    DATABASES = {"default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": unquote(database.path.lstrip("/")),
        "USER": unquote(database.username or ""),
        "PASSWORD": unquote(database.password or ""),
        "HOST": database.hostname or "",
        "PORT": database.port or "",
        "CONN_MAX_AGE": 60,
        "CONN_HEALTH_CHECKS": True,
        "OPTIONS": {"sslmode": os.environ.get("FLEET_DATABASE_SSLMODE", "require")},
    }}
elif DEMO:
    DATABASES = {"default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": RUNTIME / "fleet.sqlite3",
        "OPTIONS": {"timeout": 20},
    }}
else:
    raise ImproperlyConfigured("Production requires DATABASE_URL.")
EVIDENCE_BUCKET = os.environ.get("FLEET_EVIDENCE_BUCKET")
if not DEMO and not EVIDENCE_BUCKET:
    raise ImproperlyConfigured("Production requires a private FLEET_EVIDENCE_BUCKET.")
EVIDENCE_ROOT = RUNTIME / "evidence"

AUTH_USER_MODEL = "operations.Account"
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator", "OPTIONS": {"min_length": 12}},
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]
LOGIN_URL = "/login/"
CSRF_FAILURE_VIEW = "operations.http.csrf_failed"
TIME_ZONE = os.environ.get("FLEET_TIME_ZONE") or ("Asia/Kolkata" if DEMO else None)
if not TIME_ZONE:
    raise ImproperlyConfigured("Set FLEET_TIME_ZONE to the operation’s IANA time zone.")
ZoneInfo(TIME_ZONE)
USE_TZ = True
LANGUAGE_CODE = "en-gb"
STATIC_URL = "/static/"
STATIC_ROOT = RUNTIME / "static"
if DEMO:
    STATIC_ROOT.mkdir(mode=0o700, exist_ok=True)
STATICFILES_DIRS = [BASE_DIR / "static"]
WHITENOISE_USE_FINDERS = DEMO
WHITENOISE_MIMETYPES = {".webmanifest": "application/manifest+json"}
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
DATA_UPLOAD_MAX_MEMORY_SIZE = 5 * 1024 * 1024
