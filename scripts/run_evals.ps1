param(
    # diagnosis: fault-injection scenarios (evals/scenarios.yaml), each runs the pipeline.
    # metrics: business questions (evals/metric_questions.yaml, Module 10), answered from main; no pipeline run.
    [ValidateSet("diagnosis", "metrics")]
    [string]$Suite = "diagnosis",
    # baseline: rule-based agent (no LLM), runs in the Dagster container.
    # claude: Claude Code in headless mode, runs on this machine (needs the claude CLI; uses your plan).
    [ValidateSet("baseline", "claude")]
    [string]$Agent = "baseline",
    # Scenario ids from evals/scenarios.yaml, or question ids with -Suite metrics (-Scenarios a,b or "a,b"), or "all".
    [string[]]$Scenarios = @("all"),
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

if ($Suite -eq "metrics") {
    $evalArgs = @("-m", "evals.metric_run", "--agent", $Agent, "--questions", ($Scenarios -join ","))
}
else {
    $evalArgs = @("-m", "evals.run", "--agent", $Agent, "--scenarios", ($Scenarios -join ","))
    if ($Keep) { $evalArgs += "--keep" }
}
if ($Model) { $evalArgs += @("--model", $Model) }
if ($ClaudeBin) { $evalArgs += @("--claude-bin", $ClaudeBin) }

if ($Agent -eq "baseline") {
    & docker compose --env-file .env -f infra/docker-compose.yml exec -T -e NOVALAKE_MCP_URL=http://mcp:8765/mcp dagster-webserver python @evalArgs
}
else {
    # The harness runs here, next to the claude CLI, and reaches the services on localhost. The agent
    # starts the MCP server over stdio inside its container (docker exec), not over HTTP: host
    # security software can rewrite local HTTP responses that look like MCP traffic (ADR-018).
    $env:NOVALAKE_DAGSTER_URL = "http://localhost:3000/graphql"
    $env:NOVALAKE_NESSIE_API_URI = "http://localhost:19120/api/v2"
    $env:NOVALAKE_KAFKA_CONNECT_URL = "http://localhost:8083"  # feed faults pause and resume the connector
    $env:NOVALAKE_MCP_COMMAND = "docker exec -i novalake-mcp python -m platform_mcp.server"
    & python @evalArgs
}
exit $LASTEXITCODE
