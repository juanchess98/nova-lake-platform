# Nessie

## What it is in NovaLake

Project Nessie is the Iceberg catalog, served as Iceberg REST, with branches like git. Each environment has a branch of its name (`main`, `uat`, `dev`, `feature/<name>`); each pipeline run writes to its own branch `run-<id>`, forked from its environment's, and merges into it only when every blocking check passed (write-audit-publish). Its state persists in Postgres. Since Module 3; REST and write-audit-publish since Module 5 ([ADR-008](../decisions.md#adr-008-introduce-project-nessie-as-the-dedicated-iceberg-catalog), [ADR-013](../decisions.md#adr-013-nessie-iceberg-rest-write-audit-publish-and-duckdb)).

## How to reach it

- UI: http://catalog.novalake.localhost (or http://localhost:19120).
- API: `curl -s http://localhost:19120/api/v2/trees` lists the branches and their hashes.
- The console's **Branches** page, and the read tool `list_branches`.
- Inside a container: `python -m core.catalog diff|delete <branch>`.

## Common tasks

- Read the data as it was: `main@<hash>` is a ref like any branch (DuckDB, `compare_data`); `main~1` in `compare_data` and the console's Compare page is main one commit back, before its latest publish.
- List branches: `.\scripts\run_job.ps1 branches`, or the console's Branches page.
- See what a kept run branch changed: `python -m core.catalog diff run-<id>` in a container, or the branch's tables in the console.
- Query a run branch to diagnose a failure: `.\scripts\duck_query.ps1 -Query "SELECT ..." -Ref run-<id>`.
- Check that production did not move: compare `main`'s hash before and after a run of another environment.

## Good practices

- Never merge one environment's branch into another: data never moves between environments; promotion moves code, and the target rebuilds with its own run ([ADR-024](../decisions.md#adr-024-environments-feature-branches-and-actions-from-the-console)).
- Never merge into `main` by hand, and never delete `main`; environment branches cannot be deleted, features can ([`CLAUDE.md`](../../CLAUDE.md), boundaries).
- Delete a `run-*` branch only after its failure is diagnosed, or when asked ([`CLAUDE.md`](../../CLAUDE.md), boundaries).
- Only the `catalog/publish` asset merges, and only into the run's environment ([ADR-013](../decisions.md#adr-013-nessie-iceberg-rest-write-audit-publish-and-duckdb)).

## Known problems

- **Many `run-*` branches.** Failed and unpublished runs keep their branch on purpose, for diagnosis. Review them in the console's Branches page and delete those already diagnosed with the **Delete a run branch** action.
- **A feature's branch is missing.** Features are created by the console's **Create a feature** action, which makes the git branch, the worktree, and the Nessie branch together; a branch made by hand lacks the other two.

## References

- [Module 3 - Catalog & Metadata](../architecture/module_03_catalog_metadata_foundation.md), [Module 5 - Write-Audit-Publish](../architecture/module_05_wap_and_duckdb.md).
- [ADR-008](../decisions.md#adr-008-introduce-project-nessie-as-the-dedicated-iceberg-catalog), [ADR-011](../decisions.md#adr-011-quarantine-silver-rejects-and-persist-the-nessie-catalog), [ADR-013](../decisions.md#adr-013-nessie-iceberg-rest-write-audit-publish-and-duckdb), [ADR-024](../decisions.md#adr-024-environments-feature-branches-and-actions-from-the-console).
- Nessie documentation: https://projectnessie.org/
