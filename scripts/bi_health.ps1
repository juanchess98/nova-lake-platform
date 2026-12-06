# BI health (Module 10, ADR-022): Cube and Superset are up and every chart of every dashboard returns data.
# The check runs inside the Superset container, over the Docker network.

$envFile = ".env"
if (-not (Test-Path $envFile)) {
    Write-Error "Missing .env file at project root. Create it from .env.example first."
    Write-Host "Example: Copy-Item .env.example .env"
    exit 1
}

& docker compose --env-file .env -f infra/docker-compose.yml exec -T superset /app/.venv/bin/python /app/novalake_bootstrap.py check
exit $LASTEXITCODE
