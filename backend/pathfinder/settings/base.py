from pathlib import Path

import environ

BASE_DIR = Path(__file__).resolve().parent.parent.parent

env = environ.Env()
env_file = BASE_DIR / ".env"
if env_file.exists():
    environ.Env.read_env(str(env_file))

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

# Sprint 3: key for the JobDataLake job API (python manage.py import_jobs).
# Put it in backend/.env locally and in Azure's app settings. Never commit it.
JOBDATALAKE_API_KEY = env("JOBDATALAKE_API_KEY", default="")

# Shared secret for POST /api/internal/run-alerts/ (called hourly by the alerts-cron GitHub
# workflow). Empty or an unresolved Key Vault reference means the endpoint is disabled.
ALERTS_CRON_TOKEN = env("ALERTS_CRON_TOKEN", default="")

# Public site address, used for links inside emails (alert matches, confirmations).
SITE_URL = env("SITE_URL", default="https://path-finders.app").rstrip("/")
