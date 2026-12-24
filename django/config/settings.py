"""Settings come from the environment: DATABASE_URL, REDIS_URL, TEST_MODE (docs/AGENT_PLAYBOOK.md, section 5)."""

import os
from pathlib import Path

from psycopg.conninfo import conninfo_to_dict

SHARED_DIR = Path(__file__).resolve().parents[2] / "shared"
REDIS_URL = os.environ["REDIS_URL"]
TEST_MODE = os.environ.get("TEST_MODE") == "1"

DEBUG = False
ROOT_URLCONF = "config.urls"
INSTALLED_APPS = ["tickets"]
MIDDLEWARE = []  # No sessions, login or pages, so none of Django's usual middleware applies.
USE_TZ = True
TIME_ZONE = "UTC"

_db = conninfo_to_dict(os.environ["DATABASE_URL"])
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "HOST": _db.get("host", ""),
        "PORT": _db.get("port", ""),
        "NAME": _db.get("dbname", ""),
        "USER": _db.get("user", ""),
        "PASSWORD": _db.get("password", ""),
        "CONN_MAX_AGE": None,  # Keep connections open between requests.
    }
}

# Without this, errors are not printed when DEBUG is off.
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"stderr": {"class": "logging.StreamHandler"}},
    "loggers": {"django": {"handlers": ["stderr"], "level": "ERROR", "propagate": False}},
}
