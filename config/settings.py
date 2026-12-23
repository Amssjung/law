"""Runtime settings. All secrets and database coordinates come from the environment."""

import os
import sys
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured

from config.env import env_bool, require_env
from config.version import API_VERSION, MIN_CLIENT_VERSION, SERVICE_VERSION

BASE_DIR = Path(__file__).resolve().parent.parent

APP_ENV = require_env("APP_ENV")
if APP_ENV not in {"development", "test", "production"}:
    raise ImproperlyConfigured("APP_ENV must be development, test, or production")

if any(arg == "test" for arg in sys.argv) and APP_ENV != "test":
    raise ImproperlyConfigured(
        "Refusing to run Django tests unless APP_ENV=test and --settings=config.settings_test"
    )

SECRET_KEY = require_env("DJANGO_SECRET_KEY")
DEBUG = env_bool("DJANGO_DEBUG", default=False)
ALLOWED_HOSTS = [
    host.strip()
    for host in require_env("DJANGO_ALLOWED_HOSTS").split(",")
    if host.strip()
]

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": require_env("POSTGRES_DB"),
        "USER": require_env("POSTGRES_USER"),
        "PASSWORD": require_env("POSTGRES_PASSWORD"),
        "HOST": require_env("DB_HOST"),
        "PORT": require_env("DB_PORT"),
        "CONN_MAX_AGE": 0,
    }
}

media_path = Path(require_env("PRIVATE_MEDIA_ROOT"))
if not media_path.is_absolute():
    media_path = BASE_DIR / media_path
PRIVATE_MEDIA_ROOT = media_path.resolve()

MODEL_BACKEND = os.environ.get("MODEL_BACKEND", "off").strip().lower() or "off"
if MODEL_BACKEND not in {"off", "fixture", "ollama"}:
    raise ImproperlyConfigured("MODEL_BACKEND must be off, fixture, or ollama")

backup_path = Path(os.environ.get("BACKUP_ROOT", "./backups").strip() or "./backups")
if not backup_path.is_absolute():
    backup_path = BASE_DIR / backup_path
BACKUP_ROOT = backup_path.resolve()


ALLOW_EXTERNAL_TRANSFER = env_bool("ALLOW_EXTERNAL_TRANSFER", default=False)
HEARING_DEFAULT_MODE = os.environ.get("HEARING_DEFAULT_MODE", "disabled").strip() or "disabled"
OLLAMA_BASE_URL = os.environ.get("OLLAMA_BASE_URL", "http://127.0.0.1:11434")
OLLAMA_MODEL = os.environ.get("OLLAMA_MODEL", "qwen3:8b")
OLLAMA_DOCKER_HOST_IP = os.environ.get("OLLAMA_DOCKER_HOST_IP", "")

INSTALLED_APPS = [
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "rest_framework",
    "channels",
    "apps.accounts.apps.AccountsConfig",
    "apps.core.apps.CoreConfig",
    "apps.realtime.apps.RealtimeConfig",
    "apps.practice.apps.PracticeConfig",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "apps.core.middleware.DesktopCorsMiddleware",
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
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    }
]

AUTH_USER_MODEL = "accounts.User"
LOGIN_URL = "/manage/login/"
LOGIN_REDIRECT_URL = "/manage/"
LOGOUT_REDIRECT_URL = "/manage/login/"

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "zh-hans"
TIME_ZONE = "Asia/Shanghai"
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
STATICFILES_DIRS = [BASE_DIR / "static"]
STATIC_ROOT = BASE_DIR / "staticfiles"

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
X_FRAME_OPTIONS = "DENY"
SECURE_CONTENT_TYPE_NOSNIFF = True

if DEBUG:
    CSRF_TRUSTED_ORIGINS = [
        "http://127.0.0.1:8000",
        "http://localhost:8000",
    ]
else:
    CSRF_TRUSTED_ORIGINS = [
        origin.strip()
        for origin in os.environ.get("DJANGO_CSRF_TRUSTED_ORIGINS", "").split(",")
        if origin.strip()
    ]

if APP_ENV == "production":
    if DEBUG:
        raise ImproperlyConfigured("production refuses DJANGO_DEBUG")
    if MODEL_BACKEND == "fixture":
        raise ImproperlyConfigured("production refuses MODEL_BACKEND=fixture")
    if ALLOW_EXTERNAL_TRANSFER:
        raise ImproperlyConfigured("production refuses ALLOW_EXTERNAL_TRANSFER")
    if os.environ.get("DEMO_USER_PASSWORD", "").strip():
        raise ImproperlyConfigured("production refuses DEMO_USER_PASSWORD")
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True

CHANNEL_LAYERS = {
    "default": {"BACKEND": "channels.layers.InMemoryChannelLayer"},
}

REST_FRAMEWORK = {
    "DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.IsAuthenticated"],
    "DEFAULT_AUTHENTICATION_CLASSES": [
        "apps.accounts.authentication.DeviceSessionAuthentication",
    ],
    "DEFAULT_RENDERER_CLASSES": ["rest_framework.renderers.JSONRenderer"],
    "DEFAULT_PARSER_CLASSES": ["rest_framework.parsers.JSONParser"],
    "UNAUTHENTICATED_USER": None,
}

SERVICE_VERSION = SERVICE_VERSION
MIN_CLIENT_VERSION = MIN_CLIENT_VERSION
API_VERSION = API_VERSION
