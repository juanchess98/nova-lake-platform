# Platform health (Module 11, ADR-023): every service answers, and the gateway serves every tool by name.
# The check runs inside the console container, over the Docker network. JupyterLab is reported as OFF, not as a
# failure, when the lab profile is not started.

$envFile = ".env"
if (-not (Test-Path $envFile)) {
    Write-Error "Missing .env file at project root. Create it from .env.example first."
    Write-Host "Example: Copy-Item .env.example .env"
    exit 1
}

& docker compose --env-file .env -f infra/docker-compose.yml exec -T console python -m platform_console.health @args
exit $LASTEXITCODE
