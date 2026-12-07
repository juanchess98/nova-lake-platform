"""Central configuration for NovaLake Platform catalog, storage, and engines.

Module 5 (ADR-013): Spark and DuckDB reach Nessie through its Iceberg REST endpoint
(``<NOVALAKE_CATALOG_URI>/<ref>``) and read or write table files on MinIO with their own
credentials. ``NOVALAKE_CATALOG_REF`` selects the Nessie branch; orchestrated runs set it to
the run's branch (write-audit-publish), and direct CLI runs default to ``main``.
"""

import json
import os
import re
from pathlib import Path
from typing import Dict, List, Optional
from urllib.parse import quote, urlparse

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = PROJECT_ROOT / "data"
RAW_DATA_DIR = DATA_DIR / "raw"
WAREHOUSE_DIR = DATA_DIR / "warehouse"

# Module 7 (ADR-018): fault-injection runs read a modified copy of the raw files. The directory is
# relative to the project and must stay inside it; when unset, jobs read the contract's file_path.
RAW_DIR_ENV_VAR = "NOVALAKE_RAW_DIR"


def raw_dir_override() -> str:
    """Raw directory set for this process, or "" (read at call time so a run can set it per process)."""
    return os.getenv(RAW_DIR_ENV_VAR, "").strip()


def resolve_raw_dir(raw_dir: str) -> Path:
    """Absolute raw directory for a project-relative path. Rejects paths that leave the project."""
    root = PROJECT_ROOT.resolve()
    path = (root / raw_dir).resolve()
    if path != root and root not in path.parents:
        raise ValueError(f"Raw directory must be inside the project: {raw_dir}")
    return path


# Module 9 (ADR-020): agent workspaces. Each is a git worktree on branch agent/<id>, outside the project
# (so an agent confined to its workspace cannot read the original code or the evaluation scenarios).
# Containers mount the directory read-only at /opt/novalake-agents; evaluation runs tagged
# novalake/workspace=<id> execute that workspace's code instead of the project's.
AGENT_WORKSPACES_ENV_VAR = "NOVALAKE_AGENT_WORKSPACES"
CONTAINER_AGENT_WORKSPACES = "/opt/novalake-agents"
WORKSPACE_ID_PATTERN = re.compile(r"^[a-z0-9][a-z0-9-]{2,40}$")


def agent_workspaces_dir() -> Path:
    """Where workspaces live for this process: the host sibling directory, or the container mount."""
    configured = os.getenv(AGENT_WORKSPACES_ENV_VAR, "").strip()
    return Path(configured) if configured else PROJECT_ROOT.parent / "novalake-agent-workspaces"


def workspace_root(workspace_id: str) -> Path:
    """The code root of an agent workspace. Rejects ids that are not plain names."""
    if not WORKSPACE_ID_PATTERN.match(workspace_id or ""):
        raise ValueError(f"Invalid workspace id {workspace_id!r}: lowercase letters, digits, and dashes only")
    return agent_workspaces_dir() / workspace_id


# Dagster declares asset checks from the project's registry, and Pipes rejects a check it has not declared.
# A workspace run can carry new checks in its own registry, so the orchestrator passes the declared ones as
# JSON ({"gold/kpis": ["not_empty", ...]}); the job evaluates the others too and logs each result as a
# Dagster event (a log line, because Dagster drops a failed step's materializations): this prefix plus JSON.
DECLARED_CHECKS_ENV_VAR = "NOVALAKE_DECLARED_CHECKS"
WORKSPACE_CHECK_LOG_PREFIX = "novalake.workspace_check "


def declared_checks() -> Optional[Dict[str, List[str]]]:
    """Checks Dagster declared per asset key, or None when every registry check is declared (project code)."""
    configured = os.getenv(DECLARED_CHECKS_ENV_VAR, "").strip()
    return json.loads(configured) if configured else None


def raw_file_path(file_path: str) -> Path:
    """Path of a raw source file declared in the contract (``data/raw/orders.csv``).

    With ``NOVALAKE_RAW_DIR`` set, the file of the same name in that directory is used instead.
    """
    override = raw_dir_override()
    if not override:
        return PROJECT_ROOT / file_path
    return resolve_raw_dir(override) / Path(file_path).name


# Module 8 (ADR-019): Bronze reads either the raw CSV files ("csv") or the CDC change feed from the operational
# Postgres through Debezium and Kafka ("cdc"). Orchestrated runs use cdc (the Compose services set it); the
# default stays csv so CLI runs and tests need no Kafka. A run with a raw directory override always reads CSV:
# fault-injection scenarios break files.
SOURCE_ENV_VAR = "NOVALAKE_SOURCE"
SOURCE_CSV = "csv"
SOURCE_CDC = "cdc"
SOURCES = (SOURCE_CSV, SOURCE_CDC)


def source_mode() -> str:
    """The Bronze source for this process: ``csv`` or ``cdc`` (read at call time, like the raw directory)."""
    if raw_dir_override():
        return SOURCE_CSV
    mode = os.getenv(SOURCE_ENV_VAR, SOURCE_CSV).strip().lower() or SOURCE_CSV
    if mode not in SOURCES:
        raise ValueError(f"{SOURCE_ENV_VAR} must be one of {', '.join(SOURCES)}, not {mode!r}")
    return mode


KAFKA_BOOTSTRAP_SERVERS = os.getenv("NOVALAKE_KAFKA_BOOTSTRAP_SERVERS", "kafka:9092")
KAFKA_CONNECT_URL = os.getenv("NOVALAKE_KAFKA_CONNECT_URL", "http://kafka-connect:8083").rstrip("/")
POSTGRES_HOST = os.getenv("NOVALAKE_POSTGRES_HOST", "postgres")
POSTGRES_PORT = int(os.getenv("NOVALAKE_POSTGRES_PORT", "5432"))


def postgres_dsn() -> str:
    """libpq connection string for the operational Postgres (credentials from .env)."""
    return (
        f"host={POSTGRES_HOST} port={POSTGRES_PORT} dbname={os.getenv('POSTGRES_DB', 'novalake_ops')} "
        f"user={os.getenv('POSTGRES_USER', 'novalake')} password={os.getenv('POSTGRES_PASSWORD', '')}"
    )


ICEBERG_CATALOG = "novalake"
MEDALLION_LAYERS = ("bronze", "silver", "gold")
QUARANTINE_NAMESPACE = "quarantine"
# The dimensional model (ADR-022): granular facts and dimensions built from Silver, beside Gold.
MODEL_NAMESPACE = "model"

STORAGE_BACKEND_LOCAL = "local_filesystem"
STORAGE_BACKEND_S3 = "s3_compatible"
STORAGE_BACKEND = os.getenv("NOVALAKE_STORAGE_BACKEND", STORAGE_BACKEND_S3)

# "nessie" uses Nessie's Iceberg REST catalog. "hadoop" is an offline file-based catalog for the
# local filesystem only (no Nessie, no branches).
CATALOG_BACKEND_HADOOP = "hadoop"
CATALOG_BACKEND_NESSIE = "nessie"
CATALOG_BACKEND = os.getenv("NOVALAKE_CATALOG_BACKEND", CATALOG_BACKEND_NESSIE)

SPARK_SQL_EXTENSIONS = "org.apache.iceberg.spark.extensions.IcebergSparkSessionExtensions"
SPARK_SQL_CLI_CATALOG_IMPLEMENTATION = "in-memory"

S3_ENDPOINT = os.getenv("NOVALAKE_S3_ENDPOINT", "http://minio:9000")
S3_ACCESS_KEY = os.getenv("NOVALAKE_S3_ACCESS_KEY", "novalake")
S3_SECRET_KEY = os.getenv("NOVALAKE_S3_SECRET_KEY", "novalake123")
S3_BUCKET = os.getenv("NOVALAKE_S3_BUCKET", "novalake-lakehouse")
S3_WAREHOUSE_PREFIX = os.getenv("NOVALAKE_S3_WAREHOUSE_PREFIX", "warehouse").strip("/")
S3_REGION = os.getenv("NOVALAKE_S3_REGION", "us-east-1")

# Iceberg REST base URI; the Nessie reference (branch or tag) is appended as a path segment.
CATALOG_URI = os.getenv("NOVALAKE_CATALOG_URI", "http://nessie:19120/iceberg").rstrip("/")
# Nessie's own REST API, used to create, merge, and delete branches.
NESSIE_API_URI = os.getenv("NOVALAKE_NESSIE_API_URI", "http://nessie:19120/api/v2").rstrip("/")

# Module 10 (ADR-022): Cube, the semantic layer. Its REST API signs requests with this secret (local-only default).
CUBE_URL = os.getenv("NOVALAKE_CUBE_URL", "http://cube:4000").rstrip("/")
CUBE_API_SECRET = os.getenv("NOVALAKE_CUBE_API_SECRET", "novalake-local-cube-secret")

# Module 11 (ADR-023): the gateway (Caddy, infra/gateway/Caddyfile) gives every web interface a name under one
# domain instead of a port. Browsers resolve *.localhost to the loopback by themselves. Route -> subdomain
# ("" is the domain itself: the console); infra/gateway/Caddyfile routes the same names (tests compare them).
GATEWAY_DOMAIN = os.getenv("NOVALAKE_GATEWAY_DOMAIN", "novalake.localhost").strip().strip(".")
GATEWAY_PORT = int(os.getenv("NOVALAKE_GATEWAY_PORT", "80"))
GATEWAY_ROUTES = {
    "console": "",
    "dagster": "dagster",
    "lineage": "lineage",
    "bi": "bi",
    "storage": "storage",
    "catalog": "catalog",
    "spark": "spark",
    "lab": "lab",
}


def gateway_host(route: str) -> str:
    """Host name of a gateway route (``dagster`` -> ``dagster.novalake.localhost``)."""
    subdomain = GATEWAY_ROUTES[route]
    return f"{subdomain}.{GATEWAY_DOMAIN}" if subdomain else GATEWAY_DOMAIN


def gateway_url(route: str, path: str = "") -> str:
    """Browser URL of a gateway route, with the port only when it is not 80."""
    port = "" if GATEWAY_PORT == 80 else f":{GATEWAY_PORT}"
    return f"http://{gateway_host(route)}{port}{path}"


# Web interfaces the console checks from inside the Compose network (the gateway routes the browser to them).
SUPERSET_URL = os.getenv("NOVALAKE_SUPERSET_URL", "http://superset:8088").rstrip("/")
SPARK_MASTER_UI_URL = os.getenv("NOVALAKE_SPARK_MASTER_UI_URL", "http://spark-master:8080").rstrip("/")
GATEWAY_INTERNAL_URL = os.getenv("NOVALAKE_GATEWAY_INTERNAL_URL", "http://gateway:80").rstrip("/")

DEFAULT_BRANCH = "main"
CATALOG_REF_ENV_VAR = "NOVALAKE_CATALOG_REF"


def catalog_ref() -> str:
    """Nessie reference this process reads and writes. Read at call time so runs can set it per process."""
    return os.getenv(CATALOG_REF_ENV_VAR, DEFAULT_BRANCH)


def catalog_uri(ref: str = "") -> str:
    """Iceberg REST URI for a Nessie reference (``http://nessie:19120/iceberg/main``).

    The reference is URL-encoded: it is a path segment, and feature branches keep their git names
    (``feature/x`` -> ``.../iceberg/feature%2Fx``; ADR-024 spike). This is the only place a ref becomes a path."""
    return f"{CATALOG_URI}/{quote(ref or catalog_ref(), safe='')}"


def s3_endpoint_authority() -> str:
    parsed = urlparse(S3_ENDPOINT)
    return parsed.netloc or parsed.path


def s3_ssl_enabled() -> bool:
    return urlparse(S3_ENDPOINT).scheme.lower() == "https"


def warehouse_uri() -> str:
    """Return the warehouse location for the active storage backend."""
    if STORAGE_BACKEND == STORAGE_BACKEND_LOCAL:
        WAREHOUSE_DIR.mkdir(parents=True, exist_ok=True)
        return WAREHOUSE_DIR.as_posix()

    if STORAGE_BACKEND == STORAGE_BACKEND_S3:
        return f"s3://{S3_BUCKET}/{S3_WAREHOUSE_PREFIX}"

    raise ValueError(
        "Unsupported storage backend configured: "
        f"'{STORAGE_BACKEND}'. Expected one of: "
        f"'{STORAGE_BACKEND_LOCAL}', '{STORAGE_BACKEND_S3}'."
    )


def _catalog_key(option: str) -> str:
    return f"spark.sql.catalog.{ICEBERG_CATALOG}.{option}"


def _nessie_rest_catalog_config(ref: str) -> Dict[str, str]:
    # Nessie returns the S3 endpoint and path-style setting for each table (from its server configuration);
    # the client supplies only its own MinIO credentials and region.
    return {
        f"spark.sql.catalog.{ICEBERG_CATALOG}": "org.apache.iceberg.spark.SparkCatalog",
        _catalog_key("type"): "rest",
        _catalog_key("uri"): catalog_uri(ref),
        _catalog_key("s3.access-key-id"): S3_ACCESS_KEY,
        _catalog_key("s3.secret-access-key"): S3_SECRET_KEY,
        _catalog_key("client.region"): S3_REGION,
    }


def _hadoop_catalog_config() -> Dict[str, str]:
    if STORAGE_BACKEND != STORAGE_BACKEND_LOCAL:
        raise ValueError(
            "The 'hadoop' catalog backend only supports NOVALAKE_STORAGE_BACKEND=local_filesystem. "
            "Object storage is reached through Nessie's Iceberg REST catalog."
        )
    return {
        f"spark.sql.catalog.{ICEBERG_CATALOG}": "org.apache.iceberg.spark.SparkCatalog",
        _catalog_key("type"): "hadoop",
        _catalog_key("warehouse"): warehouse_uri(),
    }


def iceberg_catalog_config(ref: str = "") -> Dict[str, str]:
    """Build Iceberg catalog settings for Spark sessions."""
    if CATALOG_BACKEND == CATALOG_BACKEND_NESSIE:
        return _nessie_rest_catalog_config(ref)
    if CATALOG_BACKEND == CATALOG_BACKEND_HADOOP:
        return _hadoop_catalog_config()
    raise ValueError(
        "Unsupported catalog backend configured: "
        f"'{CATALOG_BACKEND}'. Expected one of: "
        f"'{CATALOG_BACKEND_HADOOP}', '{CATALOG_BACKEND_NESSIE}'."
    )


def spark_runtime_config(ref: str = "") -> Dict[str, str]:
    """Build shared Spark runtime settings for NovaLake sessions."""
    return {
        "spark.sql.extensions": SPARK_SQL_EXTENSIONS,
        **iceberg_catalog_config(ref),
    }


def spark_sql_cli_config(ref: str = "") -> Dict[str, str]:
    """Build spark-sql CLI settings, including local Hive metastore suppression."""
    return {
        **spark_runtime_config(ref),
        "spark.sql.catalogImplementation": SPARK_SQL_CLI_CATALOG_IMPLEMENTATION,
    }


def spark_conf_cli_args(include_spark_sql_cli_overrides: bool = False) -> List[str]:
    """Return Spark CLI args as alternating ``--conf`` and ``key=value`` entries."""
    args: List[str] = []
    config = (
        spark_sql_cli_config()
        if include_spark_sql_cli_overrides
        else spark_runtime_config()
    )

    for key, value in config.items():
        args.extend(["--conf", f"{key}={value}"])
    return args
