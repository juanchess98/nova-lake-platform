#!/usr/bin/env bash
# Fault-injection evaluations (Module 7, ADR-018).
#   ./scripts/run_evals.sh [baseline|claude] [scenario ids or all] [model] [--keep]
# baseline: rule-based agent (no LLM), runs in the Dagster container.
# claude: Claude Code in headless mode, runs on this machine (needs the claude CLI; uses your plan).
#   The CLI is "claude" on PATH, or the executable in NOVALAKE_CLAUDE_BIN.
# NOVALAKE_EVAL_SUITE=metrics runs the business questions of Module 10 instead (evals/metric_questions.yaml,
#   no pipeline run; the second argument lists question ids).
set -euo pipefail

cd "$(dirname "$0")/.."

agent="${1:-baseline}"
scenarios="${2:-all}"
model="${3:-}"
keep="${4:-}"

if [ ! -f .env ]; then
  echo "Missing .env file at project root. Create it from .env.example first." >&2
  exit 1
fi

suite="${NOVALAKE_EVAL_SUITE:-diagnosis}"
case "$suite" in
  diagnosis)
    args=(-m evals.run --agent "$agent" --scenarios "$scenarios")
    [ "$keep" = "--keep" ] && args+=(--keep)
    ;;
  metrics)
    args=(-m evals.metric_run --agent "$agent" --questions "$scenarios")
    ;;
  *)
    echo "Unknown suite: $suite (use diagnosis or metrics)" >&2
    exit 2
    ;;
esac
[ -n "$model" ] && args+=(--model "$model")

case "$agent" in
  baseline)
    docker compose --env-file .env -f infra/docker-compose.yml exec -T \
      -e NOVALAKE_MCP_URL=http://mcp:8765/mcp dagster-webserver python "${args[@]}"
    ;;
  claude)
    NOVALAKE_DAGSTER_URL=http://localhost:3000/graphql \
    NOVALAKE_NESSIE_API_URI=http://localhost:19120/api/v2 \
    NOVALAKE_KAFKA_CONNECT_URL=http://localhost:8083 \
    NOVALAKE_MCP_COMMAND="docker exec -i novalake-mcp python -m platform_mcp.server" \
      python "${args[@]}"
    ;;
  *)
    echo "Unknown agent: $agent (use baseline or claude)" >&2
    exit 2
    ;;
esac
