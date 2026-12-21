# Dagster

## What it is in NovaLake

Dagster orchestrates the pipeline as an asset graph: one asset per table, with its checks, partitioned by environment (`novalake_env`: `main`, `uat`, `dev`, and features). A pipeline run refreshes one environment: it writes to its own Nessie branch `run-<id>`, and the `catalog/publish` asset merges it into the environment only when every blocking check passed. Dagster also records every console action as a run of the `novalake_ops` job, served from the host. Since Module 4; environments since Module 11 ([ADR-012](../decisions.md#adr-012-asset-based-orchestration-with-dagster-and-pipes), [ADR-024](../decisions.md#adr-024-environments-feature-branches-and-actions-from-the-console)).

Two code locations:

- `orchestration.definitions`: the assets, checks, the `novalake_pipeline` and `novalake_eval` jobs, and the schedules of `governance/environments.yaml`. Dagster loads it from `main`'s worktree through `infra/dagster/code_location.py`.
- `novalake_ops`: the console's actions, served by `python -m platform_ops.server` on the host (port 4266), because they need git, `gh`, and the worktrees.

## How to reach it

- UI: http://dagster.novalake.localhost (or http://localhost:3000).
- Containers: `novalake-dagster-webserver` and `novalake-dagster-daemon`; instance settings in `orchestration/dagster.yaml`.
- The ops code location: `run_job up` starts it on the host (`python -m platform_ops.server start`; `stop` and `status` too), and `run_job down` stops the one it started ([ADR-025](../decisions.md#adr-025-reliable-operations-health-by-the-contract-a-self-starting-platform-and-a-feed-that-survives-restores)). It needs `dagster-postgres` from `requirements-dev.txt`, and `NOVALAKE_POSTGRES_HOST_PORT` in `.env` when another Postgres holds port 5432.
- From agents: the read tools `list_runs`, `get_run_status`, and `get_asset_checks` (see [MCP servers](mcp.md)).

## Common tasks

- Run the pipeline on an environment: the console's **Run the pipeline** action, or `.\scripts\run_job.ps1 pipeline -Environment dev` (default `main`).
- Backups: the `novalake_ops` location's job `novalake_backup` runs daily at 08:00 UTC (schedule `novalake_daily_backup`): it backs up, verifies the copy in temporary containers, and keeps the last seven. Its last success is the backup age in `get_environment_health`.
- Alerts on `main`: the sensor `novalake_alerts` reads `get_environment_health` every five minutes and logs one message when a problem starts (a run that did not publish, stale data, the feed stopped) and one when it ends. Set `NOVALAKE_ALERT_WEBHOOK_URL` in `.env` to also send them to Slack, Teams, Discord, or ntfy ([ADR-025](../decisions.md#adr-025-reliable-operations-health-by-the-contract-a-self-starting-platform-and-a-feed-that-survives-restores)).
- Follow a run: the console's run page (`/runs/<id>`) summarizes it and links to the run in Dagster for logs and step details.
- See why a check failed: the asset's checks in Dagster, or the asset page in the console, which links to both.
- Start or stop the production refresh: **Automation → novalake_daily_refresh**. It runs by default (`schedule_starts` in `governance/environments.yaml`); a start or stop made in Dagster is kept and wins. After the machine was off at 06:00 UTC, Dagster launches one run for the missed refresh when it starts ([ADR-025](../decisions.md#adr-025-reliable-operations-health-by-the-contract-a-self-starting-platform-and-a-feed-that-survives-restores)).
- Reload the platform code location after `main`'s worktree moved: **Deployment → Reload** in Dagster. The console's run action on `main` reloads it itself.
- Run the full test suite with Spark and Dagster: `.\scripts\run_job.ps1 test`.

## Good practices

- Launch pipeline runs only through the console or `run_job pipeline`: jobs never choose a branch, and only `catalog/publish` merges, into the run's environment ([`CLAUDE.md`](../../CLAUDE.md), conventions).
- A new or changed job updates the registry in `core/pipeline.py` (script, reads, writes, checks); Dagster's assets are generated from it ([`CLAUDE.md`](../../CLAUDE.md), conventions).
- Use `ERROR` checks when downstream products must not use a table, and `WARN` when it is usable but needs attention ([ADR-014](../decisions.md#adr-014-the-data-contract-drives-the-pipeline)).
- The console launches no job but `novalake_ops`, and no action merges a branch into an environment ([ADR-024](../decisions.md#adr-024-environments-feature-branches-and-actions-from-the-console)).
- Leave a failed run's `run-*` branch until its failure is diagnosed; delete it only then, or when asked ([`CLAUDE.md`](../../CLAUDE.md), boundaries).

## Known problems

- **Dagster runs old code on `main`.** The worktree of `main` moved (`python -m platform_ops.environments sync main`) but the code location was not reloaded. Reload it in Dagster, or let the console's run action on `main` move the worktree and reload it.
- **`novalake_ops` shows as unavailable.** The ops server is not running on the host: after a restart of the machine Docker brings the stack back, but not this host process. Run `python -m platform_ops.server start`: it starts the server and reloads the location in Dagster. Its output goes to server.log in the checkout's .dagster_ops folder, which the server creates and git ignores.
- **A pipeline run waits in the queue.** One pipeline run at a time (`novalake/kind=pipeline`, limit 1, in `orchestration/dagster.yaml`). It starts when the running one ends.
- **The ops server cannot reach Postgres.** A native Postgres on the host holds port 5432. Publish NovaLake's on another port with `NOVALAKE_POSTGRES_HOST_PORT` in `.env`.

## References

- [Module 4 - Asset-Based Orchestration](../architecture/module_04_asset_orchestration.md) and [Module 5 - Write-Audit-Publish](../architecture/module_05_wap_and_duckdb.md).
- [Module 11 phase 6 - Environments](../architecture/module_11_phase_6_environments.md).
- [ADR-012](../decisions.md#adr-012-asset-based-orchestration-with-dagster-and-pipes), [ADR-013](../decisions.md#adr-013-nessie-iceberg-rest-write-audit-publish-and-duckdb), [ADR-024](../decisions.md#adr-024-environments-feature-branches-and-actions-from-the-console).
- Dagster documentation: https://docs.dagster.io
