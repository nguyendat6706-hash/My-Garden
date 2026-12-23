import os
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured

SECRET_KEY = os.environ.get("MYGARDEN_SECRET_KEY")
if not SECRET_KEY:
    raise ImproperlyConfigured("Set MYGARDEN_SECRET_KEY.")
DEBUG = os.environ.get("MYGARDEN_DEBUG") == "1"
ALLOWED_HOSTS = os.environ.get("MYGARDEN_HOSTS", "localhost,127.0.0.1").split(",")
ROOT_URLCONF = "mygarden.urls"
INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "mygarden",
]
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]
TEMPLATES = [{
    "BACKEND": "django.template.backends.django.DjangoTemplates",
    "APP_DIRS": True,
    "OPTIONS": {"context_processors": [
        "django.template.context_processors.request",
        "django.contrib.auth.context_processors.auth",
        "django.contrib.messages.context_processors.messages",
    ]},
}]
DATABASES = {"default": {
    "ENGINE": "django.db.backends.postgresql",
    "NAME": os.environ.get("MYGARDEN_DB_NAME", "mygarden"),
    "USER": os.environ.get("MYGARDEN_DB_USER", "mygarden"),
    "PASSWORD": os.environ.get("MYGARDEN_DB_PASSWORD", ""),
    "HOST": os.environ.get("MYGARDEN_DB_HOST", "127.0.0.1"),
    "PORT": os.environ.get("MYGARDEN_DB_PORT", "5432"),
}}
LANGUAGE_CODE = "vi"
TIME_ZONE = "Asia/Ho_Chi_Minh"
USE_TZ = True
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
STATIC_URL = "/static/"
STATICFILES_DIRS = [("garden-3d", Path(__file__).resolve().parent.parent / "garden-3d")]
CSRF_FAILURE_VIEW = "mygarden.api.csrf_failure"
SESSION_COOKIE_SECURE = not DEBUG
CSRF_COOKIE_SECURE = not DEBUG
LOGIN_URL = "login"
LOGIN_REDIRECT_URL = "/don-hang/"
SIMULATION_ENABLED = DEBUG and os.environ.get("MYGARDEN_SIMULATION") == "1"
HOLD_SECONDS = int(os.environ.get("MYGARDEN_HOLD_SECONDS", "0"))
