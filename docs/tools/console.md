# Console

## What it is in NovaLake

The NovaLake console is the platform's home for people: server-rendered pages over the MCP read tier, on the environment chosen in the top bar (`main`, `uat`, `dev`, or a feature). It summarizes what spans the services and links to the tool that owns each detail, and into the editor at the line that defines it. It changes the platform only through six confirmed actions, each recorded as a `novalake_ops` run in Dagster. This wiki is one of its pages. Since Module 11 ([ADR-023](../decisions.md#adr-023-a-platform-gateway-and-the-novalake-console), [ADR-024](../decisions.md#adr-024-environments-feature-branches-and-actions-from-the-console)).

Environments are defined in `governance/environments.yaml`: each pairs a git branch (code, in its own worktree) with a Nessie branch (data), a lineage namespace, and a place in the promotion order.

## How to reach it

- http://novalake.localhost (container `novalake-console`, port 8090 on the loopback).
- The sidebar groups the pages by what you come to do: **Data** (catalog, metrics, SQL), **Operations** (runs, incidents, ingestion), **Changes** (features, branches, compare), and **Reference** (governance, wiki). Its **Run the pipeline** button opens the confirmation page of the environment's pipeline run; on a phone the sidebar becomes a row of pages, without the button (it is also on **Runs**).
- Ctrl+K opens the palette: pages, tables, measures, and wiki pages.
- Actions need the `novalake_ops` code location on the host. `run_job up` starts it (`python -m platform_ops.server start`).
- Editor links need the host paths that `run_job up` passes (`NOVALAKE_HOST_PROJECT_DIR`, `NOVALAKE_HOST_ENVIRONMENTS_DIR`).

## Common tasks

- Look at an environment: choose it in the top bar; every page then reads it and says so. Outside production a band under the top bar names it and says its numbers are previews.
- See what a change does to the data: **Compare** (`/compare`) shows every Gold and model table on two sides, then one table row by row. It opens from a feature ("What changes in the data") and from a table's history, and a promotion's confirmation shows its summary.
- Find out why runs did not publish: **Incidents** (`/incidents`). Each incident gives its cause in one sentence, what to do, the evidence, the tables it blocks, and links to where the failing check is defined and to the tool's guide. A cause the rules do not recognize says so.
- See whether the data is current: the home page's headline judges the last publish against the contract's freshness, and lists what else needs attention, such as a stopped schedule. Under it, the last run flows from the sources to the environment's branch: the pipe breaks after the layer that failed, and the branch lights up when the run published ([ADR-025](../decisions.md#adr-025-reliable-operations-health-by-the-contract-a-self-starting-platform-and-a-feed-that-survives-restores)).
- Take a change to production: create a feature, change its code from an asset's **Change this table** link, run its pipeline, then open promotion pull requests into `dev`, `uat`, and `main`, running each environment after its merge ([Module 11 demo](../architecture/module_11_platform_console.md#from-a-feature-to-production)).
- Query an environment: the **SQL** page. Ask a business question: the **Metrics** pages.
- Read the documentation: the **Wiki**; **Edit** opens a page in your editor.

## Good practices

- The console reads platform data only through the read tier; data no read tool gives is a new read tool first ([`CLAUDE.md`](../../CLAUDE.md), conventions; change type `new_console_page` in `governance/framework.yaml`).
- Console actions are the closed list of `core/actions.py`; a new one is an L4 change with an ADR amendment ([ADR-024](../decisions.md#adr-024-environments-feature-branches-and-actions-from-the-console)).
- Numbers outside production are previews; report the business's numbers from `main` ([`CLAUDE.md`](../../CLAUDE.md), conventions).
- Edit links open the project checkout or a feature's worktree, never an environment's worktree: environments change through pull requests ([ADR-024](../decisions.md#adr-024-environments-feature-branches-and-actions-from-the-console)).

## Known problems

- **Actions say the ops location is unavailable.** The host process did not come back after a restart of the machine: run `python -m platform_ops.server start`.
- **No Edit links.** The console was not started with the host paths; restart the stack with `.\scripts\run_job.ps1 up`.
- **A promotion does not open.** The source's latest pipeline run did not succeed at the commit being promoted; run the source environment first.
- **The wiki on an environment shows old documentation.** It reads the environment's worktree, which moves with its pipeline runs; a page changes there after its promotion and the environment's next run.

## References

- [Module 11 - Platform Gateway and Console](../architecture/module_11_platform_console.md), [phase 6 - Environments](../architecture/module_11_phase_6_environments.md), [phase 7 - Wiki](../architecture/module_11_phase_7_wiki.md).
- [ADR-023](../decisions.md#adr-023-a-platform-gateway-and-the-novalake-console), [ADR-024](../decisions.md#adr-024-environments-feature-branches-and-actions-from-the-console).
