param(
    [Parameter(Mandatory = $true)]
    [ValidateSet("build", "up", "down", "reset", "test", "pipeline", "simulate", "branches", "bronze", "silver", "gold", "all",
        "backup", "verify-backup", "restore-backup", "list-backups")]
    [string]$Step,
    # Module 11 (ADR-024): the environment a pipeline run refreshes (main, uat, dev, or feature/<name>).
    [string]$Environment = "main",
    # Module 12 (ADR-025): the backup folder to verify or restore (default: the latest), and the restore's confirmation.
    [string]$Backup = "",
    [switch]$Yes
)

$envFile = ".env"
if (-not (Test-Path $envFile)) {
    Write-Error "Missing .env file at project root. Create it from .env.example first."
    Write-Host "Example: Copy-Item .env.example .env"
    exit 1
}

# Module 11 phase 6.3 (ADR-024): the host paths of the checkout and the environment worktrees, for the console's
# editor links (vscode://file/...). A value in .env or the environment wins.
foreach ($pair in @(
        @("NOVALAKE_HOST_PROJECT_DIR", (Get-Location).Path),
        @("NOVALAKE_HOST_ENVIRONMENTS_DIR", (Join-Path (Split-Path (Get-Location).Path -Parent) "novalake-environments"))
    )) {
    $name, $value = $pair
    if (-not [Environment]::GetEnvironmentVariable($name) -and -not (Select-String -Path $envFile -Pattern "^$name=" -Quiet)) {
        [Environment]::SetEnvironmentVariable($name, $value)
    }
}

$submitBase = @(
    "/opt/spark/bin/spark-submit",
    "--master",
    "spark://spark-master:7077"
)

$bronzeJobs = @(
    "/opt/novalake/ingestion/batch/load_customers_to_bronze.py",
    "/opt/novalake/ingestion/batch/load_products_to_bronze.py",
    "/opt/novalake/ingestion/batch/load_orders_to_bronze.py",
    "/opt/novalake/ingestion/batch/load_order_items_to_bronze.py",
    "/opt/novalake/ingestion/batch/load_payments_to_bronze.py",
    "/opt/novalake/ingestion/batch/load_shipments_to_bronze.py"
)

$silverJobs = @(
    "/opt/novalake/transformations/bronze_to_silver/customers_silver.py",
    "/opt/novalake/transformations/bronze_to_silver/products_silver.py",
    "/opt/novalake/transformations/bronze_to_silver/orders_silver.py",
    "/opt/novalake/transformations/bronze_to_silver/order_items_silver.py",
    "/opt/novalake/transformations/bronze_to_silver/payments_silver.py",
    "/opt/novalake/transformations/bronze_to_silver/shipments_silver.py"
)

$goldJobs = @(
    "/opt/novalake/transformations/silver_to_gold/daily_revenue.py",
    "/opt/novalake/transformations/silver_to_gold/sales_by_country.py",
    "/opt/novalake/transformations/silver_to_gold/top_products.py",
    "/opt/novalake/transformations/silver_to_gold/customer_revenue.py",
    "/opt/novalake/transformations/silver_to_gold/payment_success_rate.py",
    "/opt/novalake/transformations/silver_to_gold/shipment_delivery_summary.py"
)

function Invoke-Compose {
    param([string[]]$ComposeArgs)
    docker compose --env-file .env -f infra/docker-compose.yml @ComposeArgs
    if ($LASTEXITCODE -ne 0) {
        exit $LASTEXITCODE
    }
}

function Invoke-JobList {
    param([string[]]$JobPaths)
    foreach ($jobPath in $JobPaths) {
        Invoke-Compose -ComposeArgs (@("exec", "spark-master") + $submitBase + @($jobPath))
    }
}

switch ($Step) {
    "build" { Invoke-Compose -ComposeArgs @("build", "spark-master", "dagster-webserver") }
    "up" {
        Invoke-Compose -ComposeArgs @("up", "-d", "--build")
        # ADR-025: the console's actions need the novalake_ops code location on the host. Start it unless something
        # already serves its port; a failure here leaves the stack running and says why.
        python -m platform_ops.server start
        if ($LASTEXITCODE -ne 0) { Write-Warning "Console actions are unavailable until 'python -m platform_ops.server' runs." }
    }
    "down" {
        # ADR-025: stops only the novalake_ops server that 'up' started.
        python -m platform_ops.server stop
        docker compose --env-file .env -f infra/docker-compose.yml --profile lab down --remove-orphans | Out-Null
        Invoke-Compose -ComposeArgs @("down", "--remove-orphans")
    }
    "reset" {
        # Destructive: removes Postgres (ops schema + Nessie catalog), MinIO (table data), and Kafka (CDC topics) volumes.
        Write-Host "Removing NovaLake containers and data volumes (Postgres, Nessie catalog, MinIO, Kafka)..."
        Invoke-Compose -ComposeArgs @("--profile", "lab", "down", "--volumes", "--remove-orphans")
    }
    "test" {
        # The Dagster image has Spark, pytest, and Dagster, so it runs the whole suite.
        Invoke-Compose -ComposeArgs @("exec", "-e", "NOVALAKE_REQUIRE_SPARK_TESTS=1", "dagster-webserver", "python", "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests")
    }
    "pipeline" {
        # Orchestrated run: the full asset graph with checks, recorded in Dagster (http://localhost:3000).
        # It runs the environment's code on a Nessie branch forked from the environment's branch, and publishes
        # into the environment only if every blocking check passed. The partition is the environment.
        if ($Environment -notmatch '^[a-z0-9/-]+$') { Write-Error "Invalid environment: $Environment"; exit 1 }
        $tags = '{"dagster/partition":"' + $Environment + '"}'
        # Windows PowerShell 5.1 (and Legacy argument passing) strips the quotes from a native command's
        # argument, so dagster would read {dagster/partition:main}: escape them there.
        if ($PSVersionTable.PSVersion.Major -lt 7 -or $PSNativeCommandArgumentPassing -eq "Legacy") {
            $tags = $tags.Replace('"', '\"')
        }
        Invoke-Compose -ComposeArgs @("exec", "dagster-webserver", "dagster", "job", "execute", "-m", "orchestration.definitions", "-j", "novalake_pipeline", "--tags", $tags)
    }
    "backup" {
        # Module 12 (ADR-025): dump Postgres, then copy the object store, to NOVALAKE_BACKUP_DIR (~/novalake-backups).
        python -m platform_ops.backup create
        exit $LASTEXITCODE
    }
    "verify-backup" {
        # Restores into temporary containers and compares row counts with the manifest; the platform is untouched.
        python -m platform_ops.backup verify $Backup
        exit $LASTEXITCODE
    }
    "restore-backup" {
        # Destructive: replaces the Postgres, MinIO, and Kafka volumes. Needs -Yes.
        $restoreArgs = @("-m", "platform_ops.backup", "restore", $Backup)
        if ($Yes) { $restoreArgs += "--yes" }
        python @restoreArgs
        exit $LASTEXITCODE
    }
    "list-backups" {
        python -m platform_ops.backup list
        exit $LASTEXITCODE
    }
    "simulate" {
        # Module 8: apply simulated activity to the operational Postgres (new, completed, delivered, and
        # cancelled orders; customers moving). Debezium captures it; the next "pipeline" run merges it.
        Invoke-Compose -ComposeArgs @("exec", "-T", "dagster-webserver", "python", "-m", "ingestion.cdc.simulate")
    }
    "branches" {
        # Nessie branches. Runs that failed a blocking check (or were not published) keep theirs.
        Invoke-Compose -ComposeArgs @("exec", "-T", "spark-master", "python", "-m", "core.catalog", "list")
    }
    "bronze" { Invoke-JobList -JobPaths $bronzeJobs }
    "silver" { Invoke-JobList -JobPaths $silverJobs }
    "gold" { Invoke-JobList -JobPaths $goldJobs }
    "all" {
        # Direct CLI run without orchestration (debugging): loads the raw CSV files. Prefer "pipeline".
        Invoke-JobList -JobPaths $bronzeJobs
        Invoke-JobList -JobPaths $silverJobs
        Invoke-JobList -JobPaths $goldJobs
    }
}
