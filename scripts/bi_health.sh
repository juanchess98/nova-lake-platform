#!/usr/bin/env bash
set -euo pipefail

# BI health (Module 10, ADR-022): Cube and Superset are up and every chart of every dashboard returns data.
# The check runs inside the Superset container, over the Docker network.

COMPOSE_FILE="infra/docker-compose.yml"
ENV_FILE=".env"

if [[ ! -f "$ENV_FILE" ]]; then
  echo "Missing .env file at project root. Create it from .env.example first."
  echo "Example: cp .env.example .env"
  exit 1
fi

MSYS_NO_PATHCONV=1 docker compose --env-file "$ENV_FILE" -f "$COMPOSE_FILE" exec -T superset \
  /app/.venv/bin/python /app/novalake_bootstrap.py check
