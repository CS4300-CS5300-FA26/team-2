import os
from pathlib import Path

import environ

BASE_DIR = Path(__file__).resolve().parent.parent.parent

env = environ.Env()
env_file = BASE_DIR / ".env"
if env_file.exists():
    environ.Env.read_env(str(env_file))


def drop_unresolved_keyvault_refs(environ_map=os.environ):
    """On App Service a Key Vault reference that fails to resolve is passed through as literal
    text ("@Microsoft.KeyVault(...)"). Treat those variables as unset, so every setting below
    falls back to its default (or fails with a clear "set the variable" error) instead of
    running with the reference text as a password, API key or URL."""
    for name in [k for k, v in environ_map.items() if v.lstrip().startswith("@Microsoft.KeyVault")]:
        del environ_map[name]


drop_unresolved_keyvault_refs()

SECRET_KEY = env("SECRET_KEY", default="dev-insecure-secret-key")

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "rest_framework",
    "corsheaders",
    "accounts",
    "resumes",
    "ai_intelligence",
    "listings",
    "tracking",
    "behave_django",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",  # Serve collected static files when Django runs on Railway
    "corsheaders.middleware.CorsMiddleware",  # must sit before CommonMiddleware
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "accounts.middleware.ProfileStepMiddleware",  # US1.2/US1.3: finish sign-up before using the site
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "pathfinder.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

WSGI_APPLICATION = "pathfinder.wsgi.application"
ASGI_APPLICATION = "pathfinder.asgi.application"

DATABASES = {
    "default": env.db(
        "DATABASE_URL",
        default="postgres://pathfinder:pathfinder@db:5432/pathfinder",
    )
}

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"

MEDIA_URL = "media/"
MEDIA_ROOT = BASE_DIR / "media"
RESUME_MAX_FILES = env.int("RESUME_MAX_FILES", default=10)

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

REST_FRAMEWORK = {
    # Session only: DRF's default also accepts HTTP Basic, which skips CSRF and any login throttle.
    "DEFAULT_AUTHENTICATION_CLASSES": [
        "rest_framework.authentication.SessionAuthentication",
    ],
    "DEFAULT_THROTTLE_RATES": {"alert_create": "30/hour"},
    "DEFAULT_PERMISSION_CLASSES": [
        "rest_framework.permissions.IsAuthenticated",
    ],
}


# where @login_required sends people who aren't logged in.
# The React login page.
LOGIN_URL = "/login"

# where to go after logging in, if there's no other page to go back to
LOGIN_REDIRECT_URL = "/feed"

# US1.3: new users must enter an emailed code before using the site.
# prod.py turns this off when no SMTP server is set, so nobody gets stuck on step 3.
EMAIL_VERIFICATION = True

RESUME_AI_DAILY_LIMIT = env.int("RESUME_AI_DAILY_LIMIT", default=10)


def clean_jobdatalake_key(raw):
    """Repair a mangled JobDataLake key so one bad paste cannot silently break imports.

    The prod secret once held the key pasted twice: JobDataLake then treats every call as anonymous and
    returns jobs without IDs. Strips whitespace/quotes, drops a NAME= prefix, and collapses a key that is
    the same text repeated. A good key is returned unchanged. Unresolved Key Vault references are left
    alone (the importer already refuses those).
    """
    key = (raw or "").strip().strip("\"'").strip()
    if key.startswith("@Microsoft.KeyVault"):
        return key
    if "=" in key and not key.startswith("jdl_"):
        key = key.split("=", 1)[1].strip().strip("\"'")  # JOBDATALAKE_API_KEY=jdl_...
    for copies in range(key.count("jdl_"), 1, -1):  # the same text repeated: jdl_Xjdl_X (or three times)
        unit, extra = divmod(len(key), copies)
        if not extra and key[:unit] * copies == key:
            return key[:unit]
    return key


# Sprint 3: key for the JobDataLake job API (python manage.py import_jobs).
# Put it in backend/.env locally and in Azure's app settings. Never commit it.
JOBDATALAKE_API_KEY = clean_jobdatalake_key(env("JOBDATALAKE_API_KEY", default=""))

# Shared secret for POST /api/internal/run-alerts/ (called hourly by the alerts-cron GitHub
# workflow). Empty or an unresolved Key Vault reference means the endpoint is disabled.
ALERTS_CRON_TOKEN = env("ALERTS_CRON_TOKEN", default="")

# Public site address, used for links inside emails (alert matches, confirmations).
SITE_URL = (env("SITE_URL", default="") or "https://path-finders.app").rstrip("/")  # blank counts as unset
