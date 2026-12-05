param(
    # fix: injected bugs (evals/fix_scenarios.yaml); build: data products to rebuild (evals/build_scenarios.yaml);
    # escalate: requests above the agent's level (evals/escalation_scenarios.yaml).
    [ValidateSet("fix", "build", "escalate")]
    [string]$Suite = "fix",
    # oracle: restores the original code through the branch-write tools (no LLM); checks the harness.
    # claude: Claude Code in headless mode, confined to the workspace (uses your plan).
    [ValidateSet("oracle", "claude")]
    [string]$Agent = "oracle",
    # Scenario ids of the suite (-Scenarios a,b or "a,b"), or "all".
    [string[]]$Scenarios = @("all"),
    # Commit or branch the agent workspaces start from, or "worktree" for the current files (uncommitted included).
    [string]$Base = "HEAD",
    # Model for the claude agent (for example claude-sonnet-5-5). Empty: Claude Code's default.
    [string]$Model = "",
    # Claude Code executable. Empty: NOVALAKE_CLAUDE_BIN, then "claude" on PATH.
    [string]$ClaudeBin = "",
    # Keep each workspace and its run branches for inspection.
    [switch]$Keep
)

# Code-change evaluations (Module 9, ADR-020): code fixes and data product builds. Each scenario takes 10
# to 20 minutes: a faulty pipeline run (fix only), the agent's own tests and validation runs, then the
# harness's scoring (tests with hidden tests added).
# The harness runs here, next to git and the agent workspaces, and reaches the services on localhost.

if (-not (Test-Path ".env")) {
    Write-Error "Missing .env file at project root. Create it from .env.example first."
    exit 1
}

$evalArgs = @("-m", "evals.fix_run", "--suite", $Suite, "--agent", $Agent, "--scenarios", ($Scenarios -join ","), "--base", $Base)
if ($Model) { $evalArgs += @("--model", $Model) }
if ($ClaudeBin) { $evalArgs += @("--claude-bin", $ClaudeBin) }
if ($Keep) { $evalArgs += "--keep" }

$env:PYTHONPATH = (Get-Location).Path
$env:NOVALAKE_DAGSTER_URL = "http://localhost:3000/graphql"
$env:NOVALAKE_NESSIE_API_URI = "http://localhost:19120/api/v2"
& python @evalArgs
exit $LASTEXITCODE
