#!/usr/bin/env bash
set -euo pipefail

# Export Superset's dashboards (Module 10, ADR-022) into bi/dashboards, where they are reviewed like code.
# Superset imports bi/dashboards at every start, so a dashboard changed in the UI and not exported is overwritten.

COMPOSE_FILE="infra/docker-compose.yml"
ENV_FILE=".env"
TARGET="bi/dashboards"
CONTAINER_DIR="/tmp/novalake-dashboards"

if [[ ! -f "$ENV_FILE" ]]; then
  echo "Missing .env file at project root. Create it from .env.example first."
  echo "Example: cp .env.example .env"
  exit 1
fi

MSYS_NO_PATHCONV=1 docker compose --env-file "$ENV_FILE" -f "$COMPOSE_FILE" exec -T superset \
  /app/.venv/bin/python /app/novalake_bootstrap.py export "$CONTAINER_DIR"
rm -rf "$TARGET"
MSYS_NO_PATHCONV=1 docker cp "novalake-superset:$CONTAINER_DIR" "$TARGET"
echo "Exported dashboards to $TARGET. Review the diff (git diff $TARGET) before committing."
