#!/usr/bin/env bash
set -euo pipefail

# Read-only DuckDB query over the NovaLake Iceberg catalog (Module 5, ADR-013). No Spark cluster needed.

COMPOSE_FILE="infra/docker-compose.yml"
ENV_FILE=".env"

usage() {
  echo "Usage:"
  echo "  ./scripts/duck_query.sh \"SELECT ...\"                 # read main"
  echo "  ./scripts/duck_query.sh --ref run-1a2b3c4d \"SELECT ...\""
}

if [[ ! -f "$ENV_FILE" ]]; then
  echo "Missing .env file at project root. Create it from .env.example first."
  echo "Example: cp .env.example .env"
  exit 1
fi

if [[ $# -eq 1 ]]; then
  ref_args=()
  query="$1"
elif [[ $# -eq 3 && "$1" == "--ref" ]]; then
  ref_args=(--ref "$2")
  query="$3"
else
  usage
  exit 1
fi

MSYS_NO_PATHCONV=1 docker compose --env-file "$ENV_FILE" -f "$COMPOSE_FILE" exec -T spark-master \
  python -m core.duck "${ref_args[@]}" "$query"
