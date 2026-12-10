# Spark

## What it is in NovaLake

Spark 3.5 runs every job of the pipeline: Bronze loads, Silver validation, Gold data products, and the dimensional model. It is the only writer of tables. Its session, catalog, and Iceberg settings come from `core/config.py` and `core/spark.py`, and every job runs inside `spark_job(...)` from `core/jobs.py`, which sends lineage and publishes through checks. A master and a worker run in Docker; Dagster submits jobs in client mode, so drivers and workers share Python 3.11. Since Module 1 ([ADR-001](../decisions.md#adr-001-adopt-apache-iceberg-for-core-lakehouse-tables), [ADR-005](../decisions.md#adr-005-pre-bundle-iceberg-runtime-in-custom-spark-image)).

## How to reach it

- Master UI: http://spark.novalake.localhost (or http://localhost:8080); worker UI on http://localhost:8081.
- Containers: `novalake-spark-master` and `novalake-spark-worker`, image `novalake/spark-iceberg` built from `infra/spark/Dockerfile`.
- Spark SQL on a branch: `.\scripts\sql_shell.ps1 -Query "SELECT ..."`.

## Common tasks

- Run a layer without Dagster, for debugging: `.\scripts\run_job.ps1 bronze|silver|gold|all`. These runs load the raw CSV files and write to `NOVALAKE_CATALOG_REF` (default `main`).
- Query a table with Spark SQL: `.\scripts\sql_shell.ps1 -Query "SELECT count(*) FROM novalake.silver.orders"`.
- Test a transformation: the tests call the pure functions (`transform_<entity>`, `build_<product>`, `build_<table>`) with a local SparkSession; `.\scripts\run_job.ps1 test` runs them in the container.

## Good practices

- Keep logic in pure functions that take and return DataFrames; `main()` only opens `spark_job`, reads, calls the function, and publishes ([`CLAUDE.md`](../../CLAUDE.md), conventions).
- Publish with `job.publish` or `publish_silver_incremental`, never with `write_iceberg_table` directly: publishing is what runs the checks and reports to Dagster ([`CLAUDE.md`](../../CLAUDE.md), conventions).
- Jobs never choose a branch: they read and write `NOVALAKE_CATALOG_REF`, which Dagster sets to the run's branch ([ADR-013](../decisions.md#adr-013-nessie-iceberg-rest-write-audit-publish-and-duckdb)).
- Silver rules are `QualityRule`s split with `split_by_rules`, so failures reach quarantine with a reason; never a bare `.filter()` that drops rows ([ADR-011](../decisions.md#adr-011-quarantine-silver-rejects-and-persist-the-nessie-catalog)).
- Every image that runs Spark or platform code is a stage of `infra/spark/Dockerfile`, on Python 3.11 ([`CLAUDE.md`](../../CLAUDE.md), boundaries).

## Known problems

- **Spark tests are skipped on the host.** Spark 3.5 workers do not support Python 3.13+; host runs skip them. Run `.\scripts\run_job.ps1 test` for the full suite, as CI does on Python 3.11.
- **A direct CLI run wrote to `main`.** `run_job bronze|silver|gold|all` writes to `NOVALAKE_CATALOG_REF`, `main` by default, without write-audit-publish. Use them only for debugging, or set the ref to a branch first.
- **A job cannot find a table.** Tables are `novalake.<layer>.<table>` on the run's branch; a table created on another branch is not there until it is published into the environment.

## References

- [Module 1 - Lakehouse Foundation](../architecture/module_01_lakehouse_foundation.md).
- [ADR-001](../decisions.md#adr-001-adopt-apache-iceberg-for-core-lakehouse-tables), [ADR-005](../decisions.md#adr-005-pre-bundle-iceberg-runtime-in-custom-spark-image), [ADR-009](../decisions.md#adr-009-centralize-module-3-spark-catalog-configuration-in-shared-helpers).
- Spark documentation: https://spark.apache.org/docs/3.5.1/
