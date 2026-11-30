# NovaLake: Guide for Coding Agents

NovaLake is a local-first lakehouse (Spark 3.5 + Iceberg + Nessie Iceberg REST + MinIO + Postgres, orchestrated by Dagster, with DuckDB as a read-only second engine, all in Docker Compose) that evolves module by module toward an agent-operable data platform. Read `docs/roadmap.md` for direction and `docs/decisions.md` for the ADRs before proposing architecture changes.

## Layout

- `core/config.py`: single source of truth for catalog, storage, and Spark settings. Jobs, `spark-sql` wrappers, DuckDB, and the notebook lab all derive from it. `NOVALAKE_CATALOG_REF` selects the Nessie branch.
- `core/catalog.py`: Nessie branch client (create, diff, merge, delete) for write-audit-publish.
- `core/duck.py`: DuckDB read path; attaches the same catalog read-only as `novalake`.
- `core/spark.py`: Spark session, table identifiers (`novalake.<namespace>.<table>`), Iceberg writes.
- `core/pipeline.py`: the pipeline registry. Which script writes which tables, what it reads, and each table's checks. Dagster assets are generated from it.
- `core/quality.py`: table-level checks (`DataCheck`) evaluated on published tables.
- `core/jobs.py`: job runtime. `spark_job(...)` owns the Spark session; `job.publish(layer, table, df)` writes, runs the table's checks, and reports to Dagster (Pipes) or the logs.
- `orchestration/`: Dagster code location (assets, checks, the `catalog/main` publish asset, `novalake_pipeline` job, schedule) and instance config.
- `ingestion/batch/`: raw CSV -> `novalake.bronze.*` (one script per entity).
- `transformations/bronze_to_silver/`: Bronze -> `novalake.silver.*`, with rejects in `novalake.quarantine.*`.
- `transformations/silver_to_gold/`: Silver -> `novalake.gold.*` data products.
- `metadata/datasets.yaml`: the data contract for the six entities.
- `sql/postgres_init/`: operational `ops` schema (must match the contract) and the `nessie` catalog database.
- `infra/`: Docker Compose and images. `scripts/`: PowerShell and Bash wrappers.

## Commands

Windows hosts use the PowerShell wrappers; use the `.sh` equivalents elsewhere.

- Lint: `ruff check .` (dev tools: `pip install -r requirements-dev.txt`)
- Host tests: `python -m pytest`. Spark tests skip on Python 3.13+ because Spark 3.5 workers do not support it; contract, registry, and Dagster definition tests still run.
- Full tests in the Dagster container (Spark + Dagster): `.\scripts\run_job.ps1 test`
- Start the stack: `.\scripts\run_job.ps1 up`; stop: `down`. Dagster UI: http://localhost:3000
- Pipeline (orchestrated, recorded in Dagster): `.\scripts\run_job.ps1 pipeline`. It writes to a `run-<run id>` Nessie branch and merges into `main` only if every blocking check passed.
- Nessie branches (failed runs keep theirs): `.\scripts\run_job.ps1 branches`; inside a container, `python -m core.catalog diff|delete <branch>`
- Direct CLI runs without Dagster (debugging): `bronze`, `silver`, `gold`, or `all`. They write to `NOVALAKE_CATALOG_REF` (default `main`).
- Spark SQL: `.\scripts\sql_shell.ps1 -Query "SELECT ..."`
- DuckDB (read-only, any branch, no Spark): `.\scripts\duck_query.ps1 -Query "SELECT ..." [-Ref <branch>]`
- Health: `.\scripts\lab_health.ps1` (needs the `lab` profile)

CI (`.github/workflows/ci.yml`) runs `ruff check` and `pytest` with Spark required on Python 3.11.

## Conventions

- Keep transformation logic in pure functions that take and return DataFrames (`transform_<entity>` in Silver, `build_<product>` in Gold). `main()` only opens `spark_job`, reads tables, calls the function, and publishes (`publish_silver` or `job.publish`). Tests call the pure functions with a local SparkSession.
- Never write tables with `write_iceberg_table` directly from a job: `job.publish` is what runs checks and reports to Dagster.
- Jobs never choose a branch: they read and write `NOVALAKE_CATALOG_REF`, which Dagster sets to the run's branch. Only the `catalog/main` asset merges into `main`.
- DuckDB is read-only. Spark jobs are the only writers.
- A new or changed job updates `core/pipeline.py` (script, reads, writes, checks). `tests/test_pipeline_registry.py` compares it with the script's `table_identifier` reads and its publish calls.
- Table checks are `DataCheck`s in `core/pipeline.py`. Use `ERROR` when downstream products must not use the table (it blocks them in Dagster and fails CLI runs) and `WARN` when the table is usable but needs attention.
- Silver quality checks are `QualityRule(name, condition)` entries returned by `quality_rules()` / `reference_rules()` functions (never module-level Column objects: they need an active Spark session). Use `split_by_rules` so failures go to quarantine with a reason; never add a bare `.filter()` that silently drops invalid rows.
- Rule names are snake_case descriptions of the failure (`unknown_customer`, `total_amount_mismatch`). Agents and humans read them in `_rejection_reasons`. Check names describe the expectation (`not_empty`, `unique_order_id`, `success_rate_in_range`).
- Do not change Silver or Gold output schemas, table names, or the `novalake.bronze|silver|gold` namespaces without an ADR.
- A change to an entity's columns updates `metadata/datasets.yaml`, `sql/postgres_init/001_init_ops_schema.sql`, the raw generator, and the Silver job together. `tests/test_contracts.py` fails if they drift.
- New technology or contract changes need an ADR in `docs/decisions.md` and an update to the module architecture doc.
- Every behavior change comes with a test.

## Boundaries

- Never commit `.env` or real credentials. Defaults in `.env.example` and `core/config.py` are local-only.
- `run_job reset` deletes all local data volumes (Postgres, Nessie catalog, MinIO). Ask before running it.
- Do not merge branches into `main` by hand or delete `main`. Delete a `run-*` branch only after its failure has been diagnosed or the user asked for it.
- Do not edit `data/raw/*.csv` by hand; regenerate with `scripts/data_generator/generate_commerce_data.py`.
- Notebooks in `notebooks/` are for exploration only. Pipeline logic lives in Python modules.
- All runtime images are stages of `infra/spark/Dockerfile` so Spark drivers and workers share Python 3.11. Do not add a runtime image with a different Python.
