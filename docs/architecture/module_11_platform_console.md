# Module 11 - Platform Gateway and Console

Module 11 gives people what the MCP server gives agents: one place to answer the questions that span the platform's services, and one address to reach every tool. Microsoft Fabric, Databricks, and Snowflake do this with a workspace shell around a catalog. NovaLake does it with two components: a **gateway** that gives every web interface a name instead of a port, and the **NovaLake Console**, a read-only web application built on the same read tools as the MCP server. Rationale and alternatives: ADR-023 in `docs/decisions.md`, with the spike results in its addendum.

```
Browser ──► Gateway: Caddy 2.11.9 on the host loopback, port 80 (*.novalake.localhost)
              │
              ├─ novalake.localhost ──► NovaLake Console (platform_console: Starlette, Jinja2, htmx 2.0.11)
              │                           │ in process: platform_mcp.tools.PlatformTools (read tier only)
              │                           ▼
              │          contract · Dagster · Marquez · Nessie · DuckDB · Kafka Connect · Cube
              │                           + definitions as files: bi/dashboards, semantic/reconciliation.yaml,
              │                             governance/framework.yaml
              │
              ├─ dagster.   ──► Dagster        ├─ bi.       ──► Superset
              ├─ lineage.   ──► Marquez web    ├─ storage.  ──► MinIO console
              ├─ catalog.   ──► Nessie         ├─ spark.    ──► Spark master (workers through its reverse proxy)
              └─ lab.       ──► JupyterLab (profile lab; a page says how to start it when it is off)

Console pages summarize what spans the services, then deep-link into the tool that owns the detail.
Direct ports stay for scripts, CLIs, Cube's SQL API, the MCP server, and evaluations.
```

## What Changed

| Area | Module 10 | Module 11 |
| --- | --- | --- |
| Reaching a tool | remember its port (nine web interfaces) | a name under `novalake.localhost`, linked from every console page |
| "Is the platform healthy, and did the last run publish?" | Dagster, then each service on its own | the home page: the last run as layers from the sources to `main`, the checks that need attention, the CDC feed, and the health of every service |
| "Which tables exist, and are they healthy?" | the contract file, Dagster, and DuckDB, side by side | the catalog, and one page per data asset |
| From a failed check to its cause | Dagster, then Marquez, then DuckDB, copying names | the run page: the job's error, the failed check, and links to Dagster, the lineage, and the rejected rows on the run's branch |
| Measures and dashboards | Cube's REST API, Superset | the metrics pages: owner, version, a `query_metric` form, the dashboard tiles that use each measure, and the Gold columns it reconciles with |
| "Who decides this change?" | `docs/framework.md`, or `get_change_policy` for agents | the governance page: levels, change types, and a lookup of any path or change type |
| What people and agents see | different tools | the same read tier (`PlatformTools`) |

## Components

| Component | Where | What it does |
| --- | --- | --- |
| Gateway | `infra/gateway/Caddyfile`, service `gateway` (`caddy:2.11.9`) | One name per web interface under `NOVALAKE_GATEWAY_DOMAIN`, bound to `127.0.0.1:80` only. Routes match `core.config.GATEWAY_ROUTES`. A stopped tool gets a page that says how to start it |
| Console | `platform_console/`, service `console` (`dagster` image, repository mounted read-only) | Starlette application, server-rendered with Jinja2; panels load on their own with htmx (vendored) |
| Read tier | `platform_console/read_tier.py` | The only access to platform data: the 15 read tools of the MCP server, in process. Anything else (`launch_run`, Nessie writes) raises `NotAReadTool` |
| Deep links | `platform_console/links.py` | Every link into Dagster, Marquez, Superset, MinIO, Nessie, and Spark, built from the gateway names; formats confirmed on the pinned versions |
| Health | `platform_console/health.py`, `scripts/platform_health` | Each service's health endpoint and each gateway route. JupyterLab without the `lab` profile is reported off, not failed |
| Design system | `platform_console/static/css/novalake.css`, Atkinson Hyperlegible Next and Mono (OFL, vendored) | Tokens and components every page uses; no page-specific styles |

## The Console

### Principles

- **Read-only by construction.** Every page gets platform data from `ReadTier`, which exposes only the MCP read tools. There are no write endpoints and no free SQL: queries are fixed text over contract names, and a table outside the contract, a run id that is not one, a measure outside the semantic model, or a branch that does not exist gets a 404 before any tool is asked. `tests/test_platform_console.py` fails if the console imports a writer.
- **Summaries and links, never a copy of a tool.** The console shows what spans services, and the tool that owns the detail shows the rest. Deep link formats live only in `links.py`.
- **Definitions as files, data through the read tier.** The console reads three repository files that no service owns: `bi/dashboards` (which dashboard tiles use a measure), `semantic/reconciliation.yaml` (which Gold column a measure reproduces), and `governance/framework.yaml` (the levels and change types). Everything about the platform's data and runs comes from the read tier.
- **A slow or stopped service fails only its panel.** Pages are shells whose panels load on their own; a failed panel names the service and says why.
- **Stable URLs.** Every asset, run, branch, measure, query, and policy lookup has its own address, so a link can be shared.

### Pages

| Page | Shows | Links to | Read tools |
| --- | --- | --- | --- |
| Home `/` | the last pipeline run as layers from the sources down to `main`, whether it published, the checks that need attention, the CDC feed, and the health of every service | the run, each table, each tool | `list_runs`, `get_run_status`, `get_ingestion_status`, health endpoints |
| Catalog `/catalog` | the 31 tables the contract promises, by layer in the order data flows, with owner, version, rows, and the state the last run left; filters by text and layer | asset pages | `list_datasets`, `list_runs`, `get_run_status` |
| Data asset `/datasets/<layer>.<table>` | contract schema, constraints and their Silver rules, keys, references, the job; panels: latest checks, the table on `main` (rows, freshness, contract re-check, sample), rejected rows (on `main`, or on a kept run branch with `?ref=`), lineage | Dagster asset and check, Marquez dataset, Nessie entry, MinIO folder | `describe_dataset`, `get_asset_checks`, `run_quality_check`, `query` (fixed sample), `get_rejections`, `get_lineage` |
| Runs `/runs`, `/runs/<id>` | recent runs by job; a run's outcome as a headline, the job's errors first, failed and warning checks, steps by layer, tables written, and where its branch went | Dagster run and check, Marquez dataset, the rejected rows, the kept branch | `list_runs`, `get_run_status` |
| Branches `/branches` | `main`, then every `run-*` branch a run kept, with its run and the tables it changed | the run, the tables, Nessie | `list_branches`, `list_runs` |
| Ingestion `/ingestion` | connector and tasks, replication slot and retained WAL, Kafka and Bronze offsets, lag, and Silver watermarks; `?ref=` for a kept branch | the Bronze tables | `get_ingestion_status`, `list_branches` |
| Metrics `/metrics`, `/metrics/<cube>.<measure>` | governed measures by cube; a measure's value on `main` as one value, by a dimension, or by period, with the equivalent `query_metric` call; the dashboard tiles that use it; the Gold columns it reconciles with | Superset dashboards, Gold asset pages, the reconciliation asset | `list_metrics`, `query_metric` |
| Governance `/governance` | decision levels with their change types, the boundaries no level allows, and the policy of any path or change type | the change types | `get_change_policy` |
| Search `/search` | tables and measures by name or description | asset and measure pages, Dagster, Marquez, Nessie | `list_datasets`, `list_metrics` |

### Design System

The concept is the lake as depth: sources at the surface, layers going down, and `main` as the lakebed every reader stands on. The home page draws the last run as those strata, and the governance page draws the decision levels the same way, from observing at the surface to architecture at the bed.

- **Color** carries layer (sources, Bronze, Silver, quarantine, Gold, model) and state; type carries everything else.
- **States always pair a shape with a word** (a dot for passed, a triangle for a warning, a diamond for failed, a ring for idle), so no state depends on color alone.
- **Type:** Atkinson Hyperlegible Next for text and Atkinson Hyperlegible Mono for identifiers (tables, checks, runs, measures).
- **Components:** sidebar, breadcrumb, search, panels, data tables, chips, check lists, run headers, branch cards, level badges, and form fields. Pages use only these.
- **Responsive and accessible:** the layout works from a phone (375 px; wide tables scroll inside their own frame) to a desktop, with visible focus, reduced motion respected, and forced colors supported.

## Governance (ADR-021)

| Item or change | Level | Version bump |
| --- | --- | --- |
| Item type `console` (`platform_console/*`) | L2 | none |
| `new_console_page` | L2 | none |
| A new tool behind the gateway (`infra/gateway/Caddyfile`, `GATEWAY_ROUTES`) | L4 (`new_technology`) | none |

A new console page reads platform data through the read tier, links to the tool that owns each detail, uses only the design system, and comes with a test that uses fake read tools. Data a page needs that no read tool gives is a `new_read_tool` first. What changes together and what enforces each change is in `docs/framework.md`, generated from `governance/framework.yaml`.

## Demo

With the stack up (`.\scripts\run_job.ps1 up`), every step opens by name, without a port:

1. Open http://novalake.localhost: the home page shows the last pipeline run, the checks that need attention, the CDC feed, and every service.
2. Inject a fault: `.\scripts\run_evals.ps1 -Agent baseline -Scenarios invalid_values_payments -Keep`. About 20% of payments arrive with a `payment_status` the contract does not allow. The evaluation run never publishes, and `-Keep` keeps its branch.
3. Open **Runs**, then the evaluation run. The page says it never publishes, lists the `no_rejected_rows` warning on `quarantine.payments`, and links to the check in Dagster, the lineage in Marquez, and the rejected rows on the run's branch: counts by the rule they failed, with the raw records.
4. Open **Metrics**, then `orders.revenue`: its value on `main` equals the Revenue tile of the Sales dashboard, which the page links to.
5. Open **Governance** and look up `semantic/model/cubes/orders.yml`: changing what a measure computes is L3, decided by the data owner, with a major version bump.

## Guarantees and Limits

- **Guarantees:**
  - The console cannot change a table, a branch, a run, or a file: its only access to platform data is the read tier, and its container mounts the repository read-only.
  - People and agents see the same facts, because both read through the same tools.
  - Every value a measure page shows comes from `query_metric` on `main`. The eight number tiles of the reference dashboards return the same values as the console, to the cent.
  - The gateway listens only on the host loopback.
- **Limits:**
  - There is no authentication. The console and the gateway are for a local, single-user platform, and the tools behind the gateway keep their own logins (Superset, MinIO).
  - The console summarizes; it never replaces a tool. Lineage graphs, the asset graph, dashboards, and file browsing stay in Marquez, Dagster, Superset, and MinIO.
  - Pages read when they load and do not refresh on their own. Reload to see a run that is still in progress.
  - Headless Edge on Windows does not render narrower than about 500 px, so phone layouts are checked in the browser pane's mobile viewport.

## How It Was Built

| Phase | Result |
| --- | --- |
| 0. Spike | Every interface works on its subdomain; port 80 is free; deep link formats recorded; every read call answers in under a second during a run. Starlette instead of FastAPI (already in the image). ADR-023 accepted |
| 1. Gateway, design system, home | `gateway` and `console` services, Spark's reverse proxy, `links.py`, health checks and `scripts/platform_health`, the design system, the home page |
| 2. Catalog and data assets | The catalog with filters, one page per table with four panels, links from the home page and search |
| 3. Runs, branches, ingestion | A failed run, its branch, and its errors readable in the console; the CDC state as `get_ingestion_status` reports it |
| 4. Metrics and governance | Measure pages with a `query_metric` form, dashboard tiles traced through `bi/dashboards`, Gold reconciliation, the governance page |
| 5. Framework and docs | Change type `new_console_page`, rejected rows on a kept run branch (`?ref=`), this document, `docs/evolution.md`, diagrams |
