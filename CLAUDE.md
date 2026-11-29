# NovaLake: Guide for Coding Agents

NovaLake is a local-first lakehouse (Spark 3.5 + Iceberg + Nessie + MinIO + Postgres, all in Docker Compose) that evolves module by module toward an agent-operable data platform. Read `docs/roadmap.md` for direction and `docs/decisions.md` for the ADRs before proposing architecture changes.

## Layout

- `core/config.py`: single source of truth for catalog, storage, and Spark settings. Jobs, `spark-sql` wrappers, and the notebook lab all derive from it.
- `core/spark.py`: Spark session, table identifiers (`novalake.<namespace>.<table>`), Iceberg writes.
- `ingestion/batch/`: raw CSV -> `novalake.bronze.*` (one script per entity).
- `transformations/bronze_to_silver/`: Bronze -> `novalake.silver.*`, with rejects in `novalake.quarantine.*`.
- `transformations/silver_to_gold/`: Silver -> `novalake.gold.*` data products.
- `metadata/datasets.yaml`: the data contract for the six entities.
- `sql/postgres_init/`: operational `ops` schema (must match the contract) and the `nessie` catalog database.
- `infra/`: Docker Compose and images. `scripts/`: PowerShell and Bash wrappers.

## Commands

Windows hosts use the PowerShell wrappers; use the `.sh` equivalents elsewhere.

- Lint: `ruff check .` (dev tools: `pip install -r requirements-dev.txt`)
- Host tests: `python -m pytest`. Spark tests skip on Python 3.13+ because Spark 3.5 workers do not support it; contract tests still run.
- Full tests in the Spark container: `.\scripts\run_job.ps1 test`
- Start the stack: `.\scripts\run_job.ps1 up`; stop: `down`
- Pipeline: `.\scripts\run_job.ps1 bronze`, then `silver`, then `gold` (or `all`)
- SQL: `.\scripts\sql_shell.ps1 -Query "SELECT ..."`
- Health: `.\scripts\lab_health.ps1` (needs the `lab` profile)

CI (`.github/workflows/ci.yml`) runs `ruff check` and `pytest` with Spark required on Python 3.11.

## Conventions

- Keep transformation logic in pure functions that take and return DataFrames (`transform_<entity>` in Silver, `build_<product>` in Gold). `main()` only reads tables, calls the function, and writes. Tests call the pure functions with a local SparkSession.
- Silver quality checks are `QualityRule(name, condition)` entries returned by `quality_rules()` / `reference_rules()` functions (never module-level Column objects: they need an active Spark session). Use `split_by_rules` so failures go to quarantine with a reason; never add a bare `.filter()` that silently drops invalid rows.
- Rule names are snake_case descriptions of the failure (`unknown_customer`, `total_amount_mismatch`). Agents and humans read them in `_rejection_reasons`.
- Do not change Silver or Gold output schemas, table names, or the `novalake.bronze|silver|gold` namespaces without an ADR.
- A change to an entity's columns updates `metadata/datasets.yaml`, `sql/postgres_init/001_init_ops_schema.sql`, the raw generator, and the Silver job together. `tests/test_contracts.py` fails if they drift.
- New technology or contract changes need an ADR in `docs/decisions.md` and an update to the module architecture doc.
- Every behavior change comes with a test.

## Boundaries

- Never commit `.env` or real credentials. Defaults in `.env.example` and `core/config.py` are local-only.
- `run_job reset` deletes all local data volumes (Postgres, Nessie catalog, MinIO). Ask before running it.
- Do not edit `data/raw/*.csv` by hand; regenerate with `scripts/data_generator/generate_commerce_data.py`.
- Notebooks in `notebooks/` are for exploration only. Pipeline logic lives in Python modules.
