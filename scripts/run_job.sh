#!/usr/bin/env bash
set -euo pipefail

COMPOSE_FILE="infra/docker-compose.yml"
SPARK_SUBMIT="/opt/spark/bin/spark-submit --master spark://spark-master:7077"
ENV_FILE=".env"

# Module 11 phase 6.3 (ADR-024): the host paths of the checkout and the environment worktrees, for the console's
# editor links (vscode://file/...). A value in .env or the environment wins. pwd -W gives C:/... in Git Bash.
host_dir="$(pwd -W 2>/dev/null || pwd)"
if [[ -z "${NOVALAKE_HOST_PROJECT_DIR:-}" ]] && ! grep -q '^NOVALAKE_HOST_PROJECT_DIR=' "$ENV_FILE" 2>/dev/null; then
  export NOVALAKE_HOST_PROJECT_DIR="$host_dir"
fi
if [[ -z "${NOVALAKE_HOST_ENVIRONMENTS_DIR:-}" ]] && ! grep -q '^NOVALAKE_HOST_ENVIRONMENTS_DIR=' "$ENV_FILE" 2>/dev/null; then
  export NOVALAKE_HOST_ENVIRONMENTS_DIR="$(dirname "$host_dir")/novalake-environments"
fi

BRONZE_JOBS=(
  "/opt/novalake/ingestion/batch/load_customers_to_bronze.py"
  "/opt/novalake/ingestion/batch/load_products_to_bronze.py"
  "/opt/novalake/ingestion/batch/load_orders_to_bronze.py"
  "/opt/novalake/ingestion/batch/load_order_items_to_bronze.py"
  "/opt/novalake/ingestion/batch/load_payments_to_bronze.py"
  "/opt/novalake/ingestion/batch/load_shipments_to_bronze.py"
)

SILVER_JOBS=(
  "/opt/novalake/transformations/bronze_to_silver/customers_silver.py"
  "/opt/novalake/transformations/bronze_to_silver/products_silver.py"
  "/opt/novalake/transformations/bronze_to_silver/orders_silver.py"
  "/opt/novalake/transformations/bronze_to_silver/order_items_silver.py"
  "/opt/novalake/transformations/bronze_to_silver/payments_silver.py"
  "/opt/novalake/transformations/bronze_to_silver/shipments_silver.py"
)

GOLD_JOBS=(
  "/opt/novalake/transformations/silver_to_gold/daily_revenue.py"
  "/opt/novalake/transformations/silver_to_gold/sales_by_country.py"
  "/opt/novalake/transformations/silver_to_gold/top_products.py"
  "/opt/novalake/transformations/silver_to_gold/customer_revenue.py"
  "/opt/novalake/transformations/silver_to_gold/payment_success_rate.py"
  "/opt/novalake/transformations/silver_to_gold/shipment_delivery_summary.py"
)

usage() {
  echo "Usage: ./scripts/run_job.sh {build|up|down|reset|test|pipeline [environment]|simulate|branches|bronze|silver|gold|all|backup|verify-backup [name]|restore-backup [name] --yes|list-backups}"
}

# Module 11 (ADR-024): the environment a pipeline run refreshes (main, uat, dev, or feature/<name>).
ENVIRONMENT="${2:-main}"
if [[ $# -lt 1 || $# -gt 2 || ! "$ENVIRONMENT" =~ ^[a-z0-9/-]+$ ]]; then
  usage
  exit 1
fi

if [[ ! -f "$ENV_FILE" ]]; then
  echo "Missing .env file at project root. Create it from .env.example first."
  echo "Example: cp .env.example .env"
  exit 1
fi

run_compose() {
  MSYS_NO_PATHCONV=1 docker compose --env-file "$ENV_FILE" -f "$COMPOSE_FILE" "$@"
}

run_jobs() {
  local -n jobs_ref=$1
  for job in "${jobs_ref[@]}"; do
    run_compose exec spark-master /bin/bash -lc "$SPARK_SUBMIT $job"
  done
}

case "$1" in
  build)
    run_compose build spark-master dagster-webserver
    ;;
  up)
    run_compose up -d --build
    # ADR-025: the console's actions need the novalake_ops code location on the host. Start it unless something
    # already serves its port; a failure here leaves the stack running and says why.
    "${PYTHON:-python3}" -m platform_ops.server start || echo "warning: console actions are unavailable until 'python -m platform_ops.server' runs." >&2
    ;;
  down)
    # ADR-025: stops only the novalake_ops server that 'up' started.
    "${PYTHON:-python3}" -m platform_ops.server stop || true
    run_compose --profile lab down --remove-orphans || true
    run_compose down --remove-orphans
    ;;
  reset)
    # Destructive: removes Postgres (ops schema + Nessie catalog), MinIO (table data), and Kafka (CDC topics) volumes.
    echo "Removing NovaLake containers and data volumes (Postgres, Nessie catalog, MinIO, Kafka)..."
    run_compose --profile lab down --volumes --remove-orphans
    ;;
  test)
    # The Dagster image has Spark, pytest, and Dagster, so it runs the whole suite.
    run_compose exec -e NOVALAKE_REQUIRE_SPARK_TESTS=1 dagster-webserver python -m pytest -q -p no:cacheprovider tests
    ;;
  pipeline)
    # Orchestrated run: the full asset graph with checks, recorded in Dagster (http://localhost:3000).
    # It runs the environment's code on a Nessie branch forked from the environment's branch, and publishes
    # into the environment only if every blocking check passed. The partition is the environment.
    run_compose exec dagster-webserver dagster job execute -m orchestration.definitions -j novalake_pipeline \
      --tags "{\"dagster/partition\":\"${ENVIRONMENT}\"}"
    ;;
  backup)
    # Module 12 (ADR-025): dump Postgres, then copy the object store, to NOVALAKE_BACKUP_DIR (~/novalake-backups).
    "${PYTHON:-python3}" -m platform_ops.backup create
    ;;
  verify-backup)
    # Restores into temporary containers and compares row counts with the manifest; the platform is untouched.
    "${PYTHON:-python3}" -m platform_ops.backup verify "${2:-}"
    ;;
  restore-backup)
    # Destructive: replaces the Postgres, MinIO, and Kafka volumes. Needs --yes: run_job.sh restore-backup <name> --yes
    "${PYTHON:-python3}" -m platform_ops.backup restore "${2:-latest}" ${3:-}
    ;;
  list-backups)
    "${PYTHON:-python3}" -m platform_ops.backup list
    ;;
  simulate)
    # Module 8: apply simulated activity to the operational Postgres; the next pipeline run merges it.
    run_compose exec -T dagster-webserver python -m ingestion.cdc.simulate
    ;;
  branches)
    # Nessie branches. Runs that failed a blocking check (or were not published) keep theirs.
    run_compose exec -T spark-master python -m core.catalog list
    ;;
  bronze)
    run_jobs BRONZE_JOBS
    ;;
  silver)
    run_jobs SILVER_JOBS
    ;;
  gold)
    run_jobs GOLD_JOBS
    ;;
  all)
    # Direct CLI run without orchestration (debugging): loads the raw CSV files. Prefer `pipeline`.
    run_jobs BRONZE_JOBS
    run_jobs SILVER_JOBS
    run_jobs GOLD_JOBS
    ;;
  *)
    usage
    exit 1
    ;;
esac
