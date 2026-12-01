param(
    # baseline: rule-based agent (no LLM), runs in the Dagster container.
    # claude: Claude Code in headless mode, runs on this machine (needs the claude CLI; uses your plan).
    [ValidateSet("baseline", "claude")]
    [string]$Agent = "baseline",
    # Comma-separated scenario ids from evals/scenarios.yaml, or "all".
    [string]$Scenarios = "all",
    # Model for the claude agent (for example claude-sonnet-5-5). Empty: Claude Code's default.
    [string]$Model = "",
    # Claude Code executable. Empty: NOVALAKE_CLAUDE_BIN, then "claude" on PATH.
    [string]$ClaudeBin = "",
    # Keep each run's Nessie branch and injected files for inspection.
    [switch]$Keep
)

# Fault-injection evaluations (Module 7, ADR-018). Each scenario takes a few minutes: it runs the
# pipeline (job novalake_eval, never published to main) and then asks the agent to diagnose the run.

$envFile = ".env"
if (-not (Test-Path $envFile)) {
    Write-Error "Missing .env file at project root. Create it from .env.example first."
    exit 1
}

$evalArgs = @("-m", "evals.run", "--agent", $Agent, "--scenarios", $Scenarios)
if ($Model) { $evalArgs += @("--model", $Model) }
if ($ClaudeBin) { $evalArgs += @("--claude-bin", $ClaudeBin) }
if ($Keep) { $evalArgs += "--keep" }

if ($Agent -eq "baseline") {
    & docker compose --env-file .env -f infra/docker-compose.yml exec -T -e NOVALAKE_MCP_URL=http://mcp:8765/mcp dagster-webserver python @evalArgs
}
else {
    # The harness runs here, next to the claude CLI, and reaches the services on localhost.
    $env:NOVALAKE_DAGSTER_URL = "http://localhost:3000/graphql"
    $env:NOVALAKE_NESSIE_API_URI = "http://localhost:19120/api/v2"
    $env:NOVALAKE_MCP_URL = "http://localhost:8765/mcp"
    & python @evalArgs
}
exit $LASTEXITCODE
