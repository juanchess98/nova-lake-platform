# Module 3.5 - Agent-Ready Baseline

Module 3.5 keeps the Module 3 architecture (Spark compute, MinIO storage, Nessie catalog) and the medallion contracts unchanged. It adds the feedback loops that humans and coding agents need before the platform grows: observable data quality, a durable catalog, contract checks, automated tests, and CI. Direction and rationale: ADR-010 and ADR-011 in `docs/decisions.md`.

## What Changed

| Area | Module 3 | Module 3.5 |
| --- | --- | --- |
| Silver validation | `.filter()` chains silently dropped invalid rows | Named `QualityRule`s; rejects written to `novalake.quarantine.<entity>` with reasons |
| Nessie version store | `IN_MEMORY` (lost on restart) | `JDBC2` in the `nessie` Postgres database |
| Postgres `ops` schema | 4 tables with columns that differed from the contract | 6 tables matching `metadata/datasets.yaml` exactly |
| Tests | file-existence and config checks | Silver/Gold transformation tests + contract tests |
| CI | none | GitHub Actions: `ruff check` + `pytest` with Spark |
| Agent guidance | none | `CLAUDE.md` |

## Quarantine Design

Each Silver job runs in stages:

1. `capture_raw_record`: stores the original Bronze business columns as JSON in `_raw_record`, before standardization can turn bad values into NULLs.
2. Standardize types and formats.
3. `split_by_rules` with `quality_rules()`: record-level checks (formats, allowed values, arithmetic).
4. `dedupe_latest` on the business key (superseded duplicates are not errors, so they are not quarantined).
5. `split_by_rules` with `reference_rules()`: referential checks against already-published Silver tables, using `_ref_*` helper columns added by left joins.
6. Order items only: a subtotal check (`order_subtotal_mismatch`) against the parent order.

A rule fails when its condition is FALSE or NULL. All failing rule names for a record are collected in `_rejection_reasons`, so one bad record shows every problem at once. Reference rules that depend on a parent are guarded (`~order_exists | ...`) so an unknown order reports only `unknown_order`.

Quarantine table columns: the standardized entity columns, `_ingestion_timestamp`, `_source_file`, `_raw_record`, `_rejection_reasons` (`array<string>`), and `_rejected_at`. The table is fully replaced on every run, like the Silver table, so it always describes the latest run.

`publish_silver` writes both tables and logs valid and rejected counts plus a per-reason breakdown.

Silver output schemas are unchanged: helper columns and `_raw_record` are removed and column order is fixed explicitly.

## Persistent Catalog

- `sql/postgres_init/000_create_nessie_database.sql` creates the `nessie` database on first Postgres start.
- Nessie runs with `nessie.version.store.type=JDBC2` and the `postgresql` datasource, and starts only after Postgres is healthy.
- Catalog metadata and MinIO data now share the same lifecycle: `down`/`up` keeps both, `reset` removes both.

## Contract Enforcement

`tests/test_contracts.py` checks, without Spark:

- raw CSV headers equal the contract column list, in order
- each `ops.<entity>` table has the contract's columns, order, mapped types, and nullability, and no extra tables exist
- every entity has a Bronze ingestion script and a Silver job
- primary and foreign key columns declared in the contract exist

## Test Strategy

- Spark tests use a plain local SparkSession (no Iceberg, Nessie, or MinIO) and call the pure `transform_<entity>` and `build_<product>` functions.
- Spark 3.5 Python workers do not run on Python 3.13+. On such hosts Spark tests are skipped with a message, and contract tests still run.
- `run_job test` runs the full suite inside the Spark container. CI sets `NOVALAKE_REQUIRE_SPARK_TESTS=1`, so an unusable Spark runtime fails the build instead of skipping.

## Operations

- `run_job test`: full test suite in the Spark container.
- `run_job reset`: removes containers and data volumes. Required once when upgrading from Module 3 because Postgres init scripts only run on an empty volume.
- Inspect rejects: `SELECT explode(_rejection_reasons) ... FROM novalake.quarantine.<entity>`.

## First Finding: Silently Dropped VIP Customers

The first pipeline run with quarantine reported 50 customers rejected for `invalid_customer_segment`. Since Module 1, standardization used `initcap`, which turned `VIP` into `Vip`. That value failed the segment check, so every VIP customer was dropped without a trace, and their records cascaded into further silent drops downstream:

| Entity | Rejected before the fix |
| --- | --- |
| customers | 50 |
| orders | 729 (`unknown_customer`) |
| order_items | 1,730 (`unknown_order`) |
| payments | 817 (`unknown_order`) |
| shipments | 603 (`unknown_order`) |

`canonical_segment` now maps segments case-insensitively to their canonical spelling, and a regression test covers it. After the fix every Silver entity has 0 rejects, and `gold.daily_revenue` total revenue went from 21,129,878.39 to 22,234,502.95 (+5.2%). This is the kind of problem the quarantine layer exists to make visible.

## Verification (2026-11-29)

- `run_job reset`, then `up`: Nessie started on `JDBC2` and created its `refs2`/`objs2` tables in the `nessie` database; the six `ops` tables were created.
- `run_job test` in the Spark container (Python 3.8): 50 passed.
- `run_job all`: all 18 jobs succeeded; Silver row counts equal Bronze row counts with 0 rejects.
- `down` then `up`: Gold results and quarantine tables were still visible through Nessie.

## Known Limits

- Quarantine and Silver are written in two separate Iceberg commits; a failure between them can leave them out of sync for one run. Module 5 (write-audit-publish on Nessie branches) addresses this.
- Gold products do not have quality checks yet; Module 4 adds them as Dagster asset checks.
