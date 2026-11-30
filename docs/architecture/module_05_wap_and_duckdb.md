# Module 5 - Open Catalog, Write-Audit-Publish, and DuckDB

Module 5 keeps the Module 4 asset graph, checks, and table contracts unchanged and makes publication safe. Each orchestrated run writes to its own Nessie branch and reaches `main` only if every blocking check passed. Spark and DuckDB share one open catalog protocol, Iceberg REST. Rationale: ADR-013 in `docs/decisions.md`.

## What Changed

| Area | Module 4 | Module 5 |
| --- | --- | --- |
| Catalog protocol | Nessie Iceberg client (`NessieCatalog`) | Nessie Iceberg REST (`http://nessie:19120/iceberg/<branch>`) |
| Versions | Spark 3.5.1, Iceberg 1.5.2, Nessie 0.103.3 | Spark 3.5.10, Iceberg 1.12.0, Nessie 0.110.1 |
| Storage access | Hadoop S3A, configured in every Spark session | Iceberg S3FileIO; Nessie supplies endpoint and path style per table |
| Where a run writes | `main`, the catalog readers use | the run's branch `run-<run id>` |
| Failed blocking check | downstream stops, failing table already visible on `main` | `main` unchanged; branch kept for inspection |
| Publication | implicit (each write) | `catalog/main` asset: one atomic merge of the run's branch |
| Engines | Spark | Spark (writes) and DuckDB (read-only queries) |

## Components

```mermaid
flowchart LR
    subgraph run["Dagster run 7fa023b0"]
        steps["bronze / silver / gold steps<br/>(spark-submit, NOVALAKE_CATALOG_REF=run-7fa023b0)"]
        checks{"blocking checks<br/>passed?"}
        publish["catalog/main asset<br/>merge + delete branch"]
        steps --> checks
        checks -- yes --> publish
    end
    checks -- no --> kept["branch run-7fa023b0 kept<br/>main unchanged"]
    steps -- "Iceberg REST" --> nessie["Nessie 0.110.1<br/>branches: main, run-*"]
    publish -- "Nessie API v2 merge" --> nessie
    duck["DuckDB (read-only)<br/>core/duck.py"] -- "Iceberg REST" --> nessie
    nessie --> pg[("Postgres<br/>version store")]
    steps -- S3FileIO --> minio[("MinIO<br/>table files")]
    duck -- httpfs --> minio
```

- `core/config.py` builds the REST catalog settings. `NOVALAKE_CATALOG_REF`, read when a process starts, selects the branch. Orchestrated steps set it to the run's branch, and CLI runs default to `main`.
- `core/catalog.py` creates, diffs, merges, and deletes branches through Nessie's REST API v2, using only the Python standard library. It also has a CLI: `python -m core.catalog list|diff|delete`.
- `orchestration/assets.py` gives every step the run's branch (created from `main` on first use) and defines `catalog/main`. That asset depends on every table, so Dagster runs it only after all of them, and their blocking checks, succeeded. It merges the branch into `main`, pinning the `main` hash it read, so a concurrent change to `main` makes the merge fail instead of being overwritten. Then it deletes the branch.
- `core/duck.py` attaches the same catalog in DuckDB as `novalake`, read-only, at any branch.

## Write-Audit-Publish

1. **Write.** The first step of a run creates `run-<first 8 characters of the run id>` from `main`. The id prefix is the one the Dagster UI shows. Parallel steps that race to create it reuse it. Every table of the run is written there, and reads within the run (Silver reading Bronze, Gold reading Silver) see the run's own data.
2. **Audit.** Each job evaluates its table checks on the branch and reports them to Dagster, as in Module 4. A failed ERROR check fails the step, so downstream steps and `catalog/main` do not run.
3. **Publish.** `catalog/main` merges the branch into `main` (one Nessie commit for all tables) and deletes it. Its materialization records the branch, the new `main` hash, and the published tables.

A failed run leaves its branch. List branches with `run_job branches`, see what a branch changed with `python -m core.catalog diff <branch>`, and query its data with `duck_query -Ref <branch>`. Delete it with `python -m core.catalog delete <branch>` after diagnosis.

Partial runs from the Dagster UI publish only if `catalog/main` is in the selection. Otherwise their branch stays unpublished.

## DuckDB Read Path

- **Read-only attach:** DuckDB attaches the REST catalog with `READ_ONLY`. `CREATE`, `INSERT`, and `DELETE` statements fail, so Spark remains the only writer.
- **Same table names:** tables use the same names as in Spark (`novalake.gold.daily_revenue`), and any branch can be read with `--ref`.
- **Offline extensions:** the `iceberg`, `httpfs`, and `avro` extensions are installed at image build time, so queries never download them.
- **No Spark needed:** queries run in under a second, without a Spark application. This is the basis for the Module 7 `query` tool.

```powershell
.\scripts\duck_query.ps1 -Query "SELECT * FROM novalake.gold.daily_revenue ORDER BY order_date DESC LIMIT 5"
```

## Storage Credentials

Nessie stores the warehouse location (`s3://novalake-lakehouse/warehouse`) and the MinIO endpoint, and sends them to clients with each table. Local MinIO has no STS service, so request signing is disabled and Nessie vends no credentials. Spark and DuckDB use the MinIO credentials from `.env`. Tables created before Module 5 keep their `s3a://` locations; Nessie and S3FileIO read them in place.

## Operations

- `run_job pipeline`: orchestrated run on a branch, published to `main` when every blocking check passes.
- `run_job branches`: list Nessie branches (failed runs keep theirs).
- `duck_query -Query "..." [-Ref <branch>]`: read-only DuckDB query.
- `sql_shell`: Spark SQL on `main` through the REST catalog.
- `run_job bronze|silver|gold|all`: direct CLI runs on `NOVALAKE_CATALOG_REF` (default `main`), for debugging.
- Upgrading from Module 4 needs no `reset`: the Nessie version store in Postgres and the MinIO data are reused.

## Verification (2026-11-30)

- In-place upgrade from Module 4, with no `reset`. Nessie 0.110.1 served the existing tables over Iceberg REST. Spark and DuckDB both returned the same `gold.daily_revenue`: 1155 days and 22,234,502.95.
- `run_job test` in the Dagster container: 101 passed. Host (Python 3.13): Spark tests skipped, the rest passed. `ruff check` clean.
- `run_job pipeline`: run `7fa023b0` succeeded in 142 s.
  - Steps and checks: 19 steps, 25 materializations, and 50/50 checks passed.
  - Every materialization recorded `catalog_ref = run-7fa023b0`.
  - Publication: `catalog/main` merged 24 tables into `main` and deleted the branch.
- Failure path: `silver_customers`, `silver_orders`, `gold_customer_revenue`, and `catalog/main` were materialized with the `silver/customers` `not_empty` check forced to fail by a throwaway wrapper (no repository change).
  - The step failed with `DagsterAssetCheckFailedError`.
  - No later step ran, including `catalog/main`.
  - The `main` hash did not change.
  - `silver.customers` on `main` kept its previous snapshot, while the branch `run-0d58f67a` held the new one (`core.catalog diff` listed `silver.customers` and `quarantine.customers`).
  - The test branch was deleted afterwards, and a full pipeline run returned all checks to green.
- A second full run (`8c1ba403`) also published 24 tables and deleted its branch. `run_job branches` then listed only `main`.
- DuckDB attached read-only: `CREATE TABLE` and `DELETE` on the catalog were rejected. A `count(*)` on `silver.orders` took about 0.6 s end to end, including `docker exec`.
- `lab_health` with the rebuilt notebook lab passed: Spark SQL listed the four namespaces and queried `gold.daily_revenue` through the REST catalog.
- Fresh install (2026-11-30, after `reset`): the first run wrote and checked every table on its branch, but `catalog/main` failed. On a new catalog, `main` has no commits yet (Nessie's root hash), and Nessie rejects a merge into it with "No common ancestor". The upgrade runs had not hit this because `main` already had history. Fix: when `main` has no commits, `catalog/main` fast-forwards it to the branch (Nessie's assign, pinned to the root hash). The publish metadata also counted the 4 new namespaces as tables; the diff now keeps Iceberg tables only. After the fix, the first run on an empty platform published 24 tables to new `s3://` locations (50/50 checks), and a second run took the normal merge path. Gold matched (1155 days, 22,234,502.95), and `duck_query` and `run_job branches` worked from both PowerShell and Bash.
- Manual checks in the UIs (2026-11-30):
  - Materializing only `gold/daily_revenue` from the Dagster UI left its `run-*` branch unpublished. `main` kept its hash, and `core.catalog diff` listed only `gold.daily_revenue`.
  - Selecting `gold/daily_revenue` together with `catalog/main` published one table, moved `main`, and deleted that branch.
  - The notebook kernel (PySpark (NovaLake)) used the REST catalog (`type=rest`, `uri=http://nessie:19120/iceberg/main`) and ran every cell of the starter notebook.

## Known Limits

- Nessie marks its Iceberg REST support as experimental.
- Branches from failed runs are not deleted automatically.
- Engines hold MinIO credentials; the catalog does not control storage access. Module 9 revisits vended credentials for agents.
- DuckDB is read-only by design; writes stay in Spark jobs.
