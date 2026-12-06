# Export Superset's dashboards (Module 10, ADR-022) into bi/dashboards, where they are reviewed like code.
# Superset imports bi/dashboards at every start, so a dashboard changed in the UI and not exported is overwritten.

$envFile = ".env"
if (-not (Test-Path $envFile)) {
    Write-Error "Missing .env file at project root. Create it from .env.example first."
    Write-Host "Example: Copy-Item .env.example .env"
    exit 1
}

$target = "bi/dashboards"
$containerDir = "/tmp/novalake-dashboards"

& docker compose --env-file .env -f infra/docker-compose.yml exec -T superset /app/.venv/bin/python /app/novalake_bootstrap.py export $containerDir
if ($LASTEXITCODE -ne 0) {
    exit $LASTEXITCODE
}
if (Test-Path $target) {
    Remove-Item -Recurse -Force $target
}
& docker cp "novalake-superset:$containerDir" $target
if ($LASTEXITCODE -ne 0) {
    exit $LASTEXITCODE
}
Write-Host "Exported dashboards to $target. Review the diff (git diff $target) before committing."
