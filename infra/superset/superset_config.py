"""Superset configuration for NovaLake (Module 10, ADR-022). Local-only defaults; real values come from .env.

Superset keeps its own metadata (users, datasets, charts, dashboards) in the ``superset`` database of the NovaLake
Postgres. Its only data connection is Cube's SQL API, imported with the reference dashboards from bi/dashboards.
"""

import os

SECRET_KEY = os.getenv("NOVALAKE_SUPERSET_SECRET_KEY", "novalake-local-superset-secret-key-change-me")

SQLALCHEMY_DATABASE_URI = "postgresql+psycopg2://{user}:{password}@{host}:{port}/{database}".format(
    user=os.getenv("POSTGRES_USER", "novalake"),
    password=os.getenv("POSTGRES_PASSWORD", ""),
    host=os.getenv("NOVALAKE_POSTGRES_HOST", "postgres"),
    port=os.getenv("NOVALAKE_POSTGRES_PORT", "5432"),
    database=os.getenv("NOVALAKE_SUPERSET_DATABASE", "superset"),
)

# One web process, no Celery worker and no Redis: charts query Cube synchronously, and Cube caches answers.
CACHE_CONFIG = {"CACHE_TYPE": "SimpleCache", "CACHE_DEFAULT_TIMEOUT": 300}
DATA_CACHE_CONFIG = {"CACHE_TYPE": "NullCache"}

# Local HTTP on localhost: no HTTPS redirects or strict content security policy.
TALISMAN_ENABLED = False

# Never load Superset's example datasets.
SUPERSET_LOAD_EXAMPLES = False

FEATURE_FLAGS = {"DASHBOARD_NATIVE_FILTERS": True}
