# Module 4 - Asset-Based Orchestration (Dagster)

Module 4 keeps the Module 3.5 storage, catalog, and medallion contracts unchanged and replaces script-based pipeline runs with a Dagster asset graph. Each table is an asset with checks, metadata, and run history, so humans and agents can see what exists, what depends on what, and what failed. Rationale: ADR-012 in `docs/decisions.md`.

## What Changed

| Area | Module 3.5 | Module 4 |
| --- | --- | --- |
| Pipeline runs | 18 sequential `spark-submit` calls in `run_job` | Dagster job `novalake_pipeline` over an asset graph; independent assets run in parallel |
| Pipeline description | implicit in scripts | `core/pipeline.py` registry, checked against the scripts by tests |
| Table quality | Silver row rules only; counts in logs | Table checks on every published table, reported as Dagster asset checks |
| Run history | terminal output | Dagster run and event history in Postgres (`dagster` database) |
| Runtime images | Spark on Java 11 / Python 3.8; separate lab image | One Dockerfile, stages `spark`, `dagster`, `lab`, on Java 17 / Python 3.11 |
| Tests | ran in the Spark container | run in the Dagster container (Spark + Dagster) |

## Components

```mermaid
flowchart LR
    subgraph dagster["Dagster (webserver :3000 + daemon)"]
        defs["orchestration/definitions.py<br/>assets, checks, job, schedule"]
    end
    registry["core/pipeline.py<br/>registry"] --> defs
    defs -- "spark-submit via Pipes" --> job["job script<br/>(spark_job + job.publish)"]
    job -- "materialization + check results" --> defs
    job -- "client-mode driver" --> spark["Spark master / worker"]
    spark --> iceberg["Iceberg tables<br/>Nessie catalog + MinIO"]
    dagster --> pg[("Postgres<br/>dagster DB")]
```

- `core/pipeline.py` declares 18 jobs: the script, the tables it writes, the tables it reads, and each table's checks. It has no Dagster dependency.
- `orchestration/assets.py` turns each job into a `multi_asset` (a Silver job materializes its Silver and quarantine tables) and each check into an `AssetCheckSpec`. Raw CSV files are external source assets, so lineage starts at the files.
- The asset body runs the job script with `spark-submit` through `PipesSubprocessClient`. The Spark driver runs in the Dagster container in client mode, which is why the Dagster image derives from the Spark image.
- `core/jobs.py` provides `spark_job` and `JobRun.publish`. After each write, `publish` reads the table back, records metadata, evaluates the table's checks, and reports them through Pipes, or logs them when the job runs from the CLI.

## Asset Graph

| Group | Assets | Reads |
| --- | --- | --- |
| raw | 6 CSV source assets | - |
| bronze | one per entity | `raw/<entity>` |
| silver + quarantine | one job per entity, two assets each | `bronze/<entity>` plus the Silver tables used for reference checks |
| gold | 6 data products | Silver tables |

30 assets, 50 checks, 18 steps. Silver reference checks make some Silver assets depend on others (for example `silver/orders` reads `silver/customers`), so the graph matches the actual data flow.

## Checks

| Table | Checks | Severity |
| --- | --- | --- |
| Bronze | `not_empty`, `has_contract_columns` (columns from `metadata/datasets.yaml`) | ERROR |
| Silver | `not_empty`, `unique_<primary_key>` (from the contract); customers also `unique_email` | ERROR |
| Quarantine | `no_rejected_rows` | WARN |
| Gold | `not_empty`, `unique_<grain>`, and KPI checks (`non_negative_revenue`, `success_rate_in_range`, `delivery_rate_in_range`, `units_sold_positive`, `has_orders`) | ERROR |

- ERROR checks are blocking: if one fails, Dagster does not run downstream assets in that run. The table itself has already been written; Module 5 moves writes into a Nessie branch so a failed check also prevents publication.
- WARN checks mark the asset in the UI without stopping the run. Rejected Silver records are a WARN because the Silver table is still valid.
- Silver record rules (`QualityRule`, ADR-011) are unchanged. Table checks add a second layer on the published result.

## Materialization Metadata

Every materialization records `table`, `row_count`, and the Iceberg `snapshot_id`. Quarantine materializations add `rejections_by_reason`. Bronze adds the `source_file`.

## Operations

- `run_job up`: starts the stack, including `dagster-webserver` (http://localhost:3000) and `dagster-daemon`.
- `run_job pipeline`: runs `novalake_pipeline` and records it in Dagster.
- `run_job bronze|silver|gold|all`: direct CLI runs without Dagster, for debugging. They exit non-zero when an ERROR check fails.
- `run_job test`: full test suite in the Dagster container.
- `novalake_daily_refresh`: 06:00 daily schedule, off by default.
- Dagster creates its `dagster` database at startup (`orchestration/bootstrap_storage.py`), so upgrading from Module 3.5 does not need `reset`.
- Parallelism: up to 3 concurrent Spark applications (`NOVALAKE_MAX_PARALLEL_SPARK_APPS`) with 4 cores each (`NOVALAKE_SPARK_CORES_PER_RUN`). One pipeline run at a time (`QueuedRunCoordinator`, `max_concurrent_runs: 1`), because runs fully replace the tables.

## Verification (2026-11-29)

- Upgrade in place from Module 3.5 with `run_job up` (no `reset`): images rebuilt, the `dagster` database created at startup, webserver and daemon on Dagster 1.13.31, Spark workers on Python 3.11.
- `run_job test` in the Dagster container: 90 passed. Host (Python 3.13): Spark tests skipped, the rest passed. `ruff check` clean.
- `run_job pipeline`: run succeeded in 143 s; 18/18 steps, 24 materializations, 50/50 checks passed (44 ERROR, 6 WARN). Bronze assets ran 3 at a time in about 18 s each.
- Gold results equal Module 3.5: `gold.daily_revenue` has 1155 days and 22,234,502.95 total revenue.
- `lab_health` with the rebuilt notebook lab: passed.
- Blocking check, end to end: `silver_customers`, `silver_orders`, and `gold_customer_revenue` were materialized in Dagster with the `silver/customers` `not_empty` check forced to fail by a throwaway wrapper around the unchanged job script (no repository change). The step failed with `DagsterAssetCheckFailedError` ("1 blocking asset check failed with ERROR severity"), and the downstream steps never started. The Iceberg snapshots of `silver.orders` and `gold.customer_revenue` did not change. `silver.customers` had already been rewritten (same 1000 rows), as described in Known Limits. A full `run_job pipeline` afterwards returned every check to green.

Issues found during verification:

- Pipes rejects plain dict metadata values (it reads them as `{raw_value, type}`), so dict and list metadata are sent as typed JSON.
- Spark 3.5 fails with an internal assertion when a `NOT(coalesce(...))` filter is pushed down to an Iceberg scan. Row checks count failures with an aggregate instead of a filter. Local unit tests did not catch this because test DataFrames are not DSv2 sources.
- The notebook lab did not start on Windows checkouts: Git converted `start_notebook_lab.sh` to CRLF. `.gitattributes` now keeps `*.sh` files as LF.

## Known Limits

- A blocking check runs after the table is written, so a failing table is already visible to readers until it is fixed or rerun. Downstream tables keep their previous snapshot. Closed in Module 5: runs write to a Nessie branch and publish to `main` only when every blocking check passes (`docs/architecture/module_05_wap_and_duckdb.md`).
- Gold row checks are hand-written in the registry; Module 6 revisits generating checks from contracts.
- Every step starts its own Spark application (JVM startup per asset). This is acceptable at this data size and keeps each job independent.
- Python 3.11 comes from the deadsnakes PPA on top of the official Spark image, which ships Python 3.10.
