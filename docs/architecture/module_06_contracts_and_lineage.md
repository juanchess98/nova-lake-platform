# Module 6 - Data Contracts and Lineage

Module 6 turns `metadata/datasets.yaml` from documentation into the specification the pipeline runs on. Every job also reports OpenLineage events to Marquez. Table names, namespaces, and data values are unchanged. Silver monetary columns now match the contract type (see "What Changed"). Rationale: ADR-014 (contracts), ADR-015 (lineage), and ADR-016 (SQL modeling layer, deferred) in `docs/decisions.md`.

## What Changed

| Area | Module 5 | Module 6 |
| --- | --- | --- |
| Data contract | entity columns, documentation only | format 2: per-dataset version, owner, freshness, keys, column constraints, and Gold data products |
| Silver record rules | written by hand in each job | generated from column constraints. Jobs keep cross-column and reference rules only |
| Schema checks | Bronze columns only | ERROR `matches_contract_schema` on every Silver and Gold table, and a WARN `no_unexpected_columns` check on Bronze |
| Silver money columns | `decimal(13,2)` (drifted from the contract) | `decimal(12,2)`, as the contract says. Values unchanged |
| Contract changes | unchecked | CI rejects breaking changes without a major version bump |
| Dagster assets | descriptions and checks | plus owners, freshness policies, contract versions, and column schemas from the contract |
| Lineage | Dagster asset graph | plus OpenLineage events for every job, collected by Marquez (UI on :3001) |
| Python runtime | deadsnakes PPA | standalone Python 3.11 installed by `uv` (same version, 3.11.18) |

## Components

```mermaid
flowchart LR
    contract["metadata/datasets.yaml<br/>(contract, format 2)"] --> model["core/contracts.py"]
    model --> registry["core/pipeline.py<br/>checks, owners, freshness"]
    model --> rules["Silver contract_rules()"]
    model --> ci["scripts/check_contract.py<br/>(CI, pull requests)"]
    registry --> dagster["Dagster assets<br/>owners, freshness, schema"]
    rules --> jobs["Spark jobs<br/>spark_job + job.publish"]
    registry --> jobs
    jobs -- "OpenLineage START / COMPLETE / FAIL" --> marquez["Marquez API :5000<br/>UI :3001"]
    dagster -- "publish_main event" --> marquez
    marquez --> pg[("Postgres<br/>marquez DB")]
```

## The Contract

```yaml
entities:
  orders:
    version: 1.0.0
    primary_key: order_id
    foreign_keys: [customer_id -> customers.customer_id]
    columns:
      - {name: order_status, type: string, nullable: false, allowed_values: [completed, pending, cancelled]}
      - {name: tax_amount, type: "decimal(12,2)", nullable: false, minimum: 0}
data_products:
  daily_revenue:
    version: 1.0.0
    grain: [order_date, currency]
    columns: [...]
```

Defaults apply to every dataset unless it overrides them: owner `team:novalake-platform`, and freshness that warns after 26 h and fails after 50 h. The pipeline runs daily, so warn means one missed run and fail means two. Shared value lists, such as countries and payment methods, use YAML anchors.

### What the pipeline does with it

| Contract field | Used by |
| --- | --- |
| `file_path`, `columns` (entities) | Bronze reads the file. `has_contract_columns` (ERROR) and `no_unexpected_columns` (WARN) |
| column constraints | Silver record rules, named by convention (below) |
| `type`, `nullable` | `matches_contract_schema` (ERROR) on Silver and Gold, and the Dagster column schema |
| `primary_key`, `unique_keys`, `grain` | `unique_*` checks on Silver and Gold |
| `foreign_keys` | a test requires the matching `unknown_<entity>` reference rule in the Silver job |
| `owner`, `freshness`, `version` | Dagster asset owners, `FreshnessPolicy.time_window`, `contract_version` metadata, and OpenLineage ownership |
| `description` | Silver and Gold asset descriptions, and OpenLineage documentation |

### Generated rule names

| Constraint | Rule |
| --- | --- |
| `pattern` | `invalid_<col>` |
| `allowed_values` | `invalid_<col>` |
| `minimum: 0` | `negative_<col>` |
| `exclusive_minimum: 0` | `non_positive_<col>` |
| any other range | `<col>_out_of_range` |
| `nullable: false` without a value rule | `missing_<col>` |

The generated rules reproduce the existing names, except `unsupported_currency`, which becomes `invalid_currency`. They also add `missing_*` rules for non-nullable columns that had none, such as `missing_first_name`. Before the change, Silver had no NULLs in those columns and quarantine was empty, so no rows moved.

## Contract Versioning

`scripts/check_contract.py --base origin/<base branch>` runs in CI on pull requests:

| Change | Required bump |
| --- | --- |
| column removed, type or nullability changed, key or grain changed | major (`1.0.0` -> `2.0.0`) |
| column added | at least minor (`1.0.0` -> `1.1.0`) |
| constraint tightened: new pattern or allowed values, fewer allowed values, higher minimum, lower maximum, new foreign key (ADR-021) | major |
| constraint relaxed: more allowed values, lower minimum, higher maximum, a constraint removed (ADR-021) | at least minor |
| a case of a Gold product's pinned meaning changed or removed, `metadata/definitions/<product>.yaml` (ADR-021) | major, for that product |
| description, owner, freshness, a new definition case | none |
| dataset removed | rejected (needs an ADR and a migration) |

## Lineage

`core/lineage.py` builds the events, and `spark_job` sends them:

- **START:** the job, its inputs from the registry, and a `parent` facet pointing to the Dagster run when orchestrated.
- **COMPLETE or FAIL:** each written table, with:
  - `schema`;
  - `version` (the Iceberg snapshot);
  - `dataQualityAssertions` (every table check and its result);
  - `ownership` and `documentation` from the contract;
  - a `nessie_ref` tag (the run's branch);
  - `outputStatistics` (row count).
- **publish_main:** emitted by the `catalog/main` asset after the merge, with the branch and the new `main` hash.

Datasets: the raw CSV files are in the `file` namespace (`data/raw/orders.csv`), and tables are in the `novalake` namespace (`silver.orders`). Marquez names orchestrated jobs after their parent (`novalake_pipeline.silver_orders`). Direct CLI runs appear without a parent (`gold_daily_revenue`).

Lineage never fails a job. An empty `NOVALAKE_LINEAGE_URL` disables it, and send errors are logged once per job.

## Operations

- Marquez UI: http://localhost:3001. API: http://localhost:5000/api/v1. Its database `marquez` is created at startup (`orchestration/bootstrap_storage.py`), so upgrading needs no `reset`.
- Lineage API example: `curl "http://localhost:5000/api/v1/lineage?nodeId=dataset:novalake:gold.daily_revenue&depth=20"`.
- Check a contract change locally: `python scripts/check_contract.py --base origin/main`.
- Freshness: Dagster's freshness daemon evaluates the policies. See each asset's **Freshness** status in the UI.

## Verification (2026-11-30)

- Before the change, Silver had no NULLs in non-nullable columns, and every quarantine table was empty. The generated rules therefore could not move rows.
- `run_job test` in the Dagster container: 129 passed. The tests include generated rules rejecting with `invalid_currency` and `missing_first_name`, and Silver output passing the schema check. Host: Spark tests skipped, the rest passed. `ruff check` clean.
- `run_job pipeline`: run `c9684335` succeeded in 140 s.
  - Checks: 19 steps and 68/68 checks passed. That is the 50 from Module 5, plus 6 `no_unexpected_columns` and 12 `matches_contract_schema`.
  - Publication: 24 tables published.
  - Silver money columns are now `decimal(12,2)`.
  - Gold matches: 1155 days and 22,234,502.95.
- Marquez received the run, the publish step, and every job (`file` and `novalake` namespaces). The lineage graph of `gold.daily_revenue` has 49 nodes: 6 CSV files, 24 tables, and 19 jobs. `silver.orders` shows its schema, assertions, owner, version, and `nessie_ref`.
- A direct CLI run of `daily_revenue.py` reported `gold_daily_revenue` (COMPLETED, no parent) with input `silver.orders` and output `gold.daily_revenue`.
- Freshness: the daemon evaluated the policies, and `gold/daily_revenue` and `silver/orders` were `PASS`.
- `check_contract.py` against a git commit with the current contract:
  - removing `orders.payment_method` and adding a Gold column failed with exit code 1, asking for a major and a minor bump;
  - after bumping `orders` to `2.0.0` and `daily_revenue` to `1.1.0`, it passed.
- The image build had failed because Launchpad (deadsnakes PPA) was unreachable. With `uv`, the build no longer depends on it.

## Known Limits

- Lineage is table-level. Column-level lineage would need the OpenLineage Spark agent (ADR-015).
- Gold types in the contract follow Spark's decimal arithmetic and are maintained by hand. The schema check catches a mismatch on the next run.
- Silver standardization (casting, casing) is still code. Only the validation rules are generated.
- Freshness fails when the stopped daily schedule is not turned on. That is the expected signal, not a bug.
