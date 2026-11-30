param(
    [Parameter(Mandatory = $true)]
    [string]$Query,
    # Nessie branch or tag to read. Defaults to main (published data).
    [string]$Ref = ""
)

# Read-only DuckDB query over the NovaLake Iceberg catalog (Module 5, ADR-013). No Spark cluster needed.

$envFile = ".env"
if (-not (Test-Path $envFile)) {
    Write-Error "Missing .env file at project root. Create it from .env.example first."
    Write-Host "Example: Copy-Item .env.example .env"
    exit 1
}

$duckArgs = @("compose", "--env-file", ".env", "-f", "infra/docker-compose.yml", "exec", "-T", "spark-master", "python", "-m", "core.duck")
if ($Ref) {
    $duckArgs += @("--ref", $Ref)
}
$duckArgs += $Query

& docker @duckArgs
exit $LASTEXITCODE
