#!/usr/bin/env bash
set -euo pipefail

# Platform health (Module 11, ADR-023): every service answers, and the gateway serves every tool by name.
# The check runs inside the console container, over the Docker network. JupyterLab is reported as OFF, not as a
# failure, when the lab profile is not started.

COMPOSE_FILE="infra/docker-compose.yml"
ENV_FILE=".env"

if [[ ! -f "$ENV_FILE" ]]; then
  echo "Missing .env file at project root. Create it from .env.example first."
  echo "Example: cp .env.example .env"
  exit 1
fi

MSYS_NO_PATHCONV=1 docker compose --env-file "$ENV_FILE" -f "$COMPOSE_FILE" exec -T console \
  python -m platform_console.health "$@"
