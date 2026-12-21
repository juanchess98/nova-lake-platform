# DuckDB

## What it is in NovaLake

DuckDB is the second engine: fast, read-only queries over the same Iceberg tables, on any Nessie branch, without Spark. `core/duck.py` attaches the catalog read-only as `novalake`. The read tool `query`, the console's SQL page, and Cube all read through it. Since Module 5 ([ADR-013](../decisions.md#adr-013-nessie-iceberg-rest-write-audit-publish-and-duckdb)).

## How to reach it

- From the host: `.\scripts\duck_query.ps1 -Query "SELECT ..." [-Ref <branch>]`.
- The console's **SQL** page: one `SELECT` on the chosen environment, up to 200 rows.
- The read tool `query`: one `SELECT` (or `DESCRIBE`, `SHOW`, `SUMMARIZE`) at a ref, up to 500 rows.

## Common tasks

- Compare two branches in one query: `core.duck.connect_refs({"base": "main", "other": "dev"})` attaches the catalog once per side (read-only); the read tool `compare_data` uses it.
- Compare an environment with production: run the same query with `-Ref dev` and without.
- Diagnose a failed run: query its kept branch, `-Ref run-<id>`.
- Look at rejected rows: `SELECT * FROM novalake.quarantine.orders` with `_rejection_reasons`, or the read tool `get_rejections`.

## Good practices

- DuckDB is read-only; Spark jobs are the only writers ([`CLAUDE.md`](../../CLAUDE.md), conventions).
- Business numbers come from the governed measures (`query_metric`), never from SQL written by hand over Gold: a hand-written aggregate can count what the measure excludes ([ADR-022](../decisions.md#adr-022-a-semantic-layer-and-bi-a-dimensional-model-cube-and-apache-superset)).
- The `query` tool accepts one statement and refuses writes; `platform_mcp/readonly_sql.py` is the guard ([ADR-018](../decisions.md#adr-018-platform-mcp-server-tool-permission-tiers-and-fault-injection-evaluations)).

## Known problems

- **A table is missing on a branch.** The branch was forked before the table was published, or the run never wrote it. Check the branch in the console's Branches page.
- **A query is refused.** More than one statement, or a statement that is not a read; the error says which.

## References

- [Module 5 - Write-Audit-Publish and DuckDB](../architecture/module_05_wap_and_duckdb.md).
- [ADR-013](../decisions.md#adr-013-nessie-iceberg-rest-write-audit-publish-and-duckdb), [ADR-018](../decisions.md#adr-018-platform-mcp-server-tool-permission-tiers-and-fault-injection-evaluations).
- DuckDB Iceberg extension: https://duckdb.org/docs/stable/core_extensions/iceberg/overview
