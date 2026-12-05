#!/usr/bin/env bash
# Code-change evaluations (Module 9, ADR-020): code fixes and data product builds. 10 to 20 minutes each.
#   ./scripts/run_fix_evals.sh [oracle|claude] [scenario ids or all] [model] [--keep] [base] [fix|build]
# base: commit or branch the workspaces start from (default HEAD), or "worktree" for the current files.
# suite: fix (injected bugs, default), build (data products to rebuild), or escalate (requests above the agent's level).
# oracle: restores the original code through the branch-write tools (no LLM); checks the harness.
# claude: Claude Code in headless mode, confined to the agent workspace (uses your plan).
#   The CLI is "claude" on PATH, or the executable in NOVALAKE_CLAUDE_BIN.
# The harness runs on this machine, next to git and the agent workspaces.
set -euo pipefail

cd "$(dirname "$0")/.."

agent="${1:-oracle}"
scenarios="${2:-all}"
model="${3:-}"
keep="${4:-}"
base="${5:-HEAD}"
suite="${6:-fix}"

if [ ! -f .env ]; then
  echo "Missing .env file at project root. Create it from .env.example first." >&2
  exit 1
fi
case "$agent" in
  oracle|claude) ;;
  *) echo "Unknown agent: $agent (use oracle or claude)" >&2; exit 2 ;;
esac

args=(-m evals.fix_run --suite "$suite" --agent "$agent" --scenarios "$scenarios" --base "$base")
[ -n "$model" ] && args+=(--model "$model")
[ "$keep" = "--keep" ] && args+=(--keep)

PYTHONPATH="$(pwd)" \
NOVALAKE_DAGSTER_URL=http://localhost:3000/graphql \
NOVALAKE_NESSIE_API_URI=http://localhost:19120/api/v2 \
  python "${args[@]}"
