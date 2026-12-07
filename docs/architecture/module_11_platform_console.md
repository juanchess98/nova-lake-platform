# Module 11 - Platform Gateway and Console (Plan)

Status: planned; the spike (phase 0) is done and ADR-023 is accepted. Rationale, alternatives, and the spike results: ADR-023 in `docs/decisions.md`.

Module 11 gives people what the MCP server gives agents: one place to answer the questions that span the platform's services, and one address to reach every tool. Microsoft Fabric, Databricks, and Snowflake do this with a workspace shell around a catalog. NovaLake does it with two components:

- a **gateway** that gives every interface a name instead of a port;
- the **NovaLake Console**, a read-only web application built on the same read tools as the MCP server.

```
Browser ──► Gateway: Caddy on the host loopback (*.novalake.localhost)
              │
              ├─ novalake.localhost ──► NovaLake Console (platform_console: Starlette, Jinja2, htmx)
              │                           │ in process: platform_mcp.tools.PlatformTools (read tier)
              │                           ▼
              │          contract · Dagster · Marquez · Nessie · DuckDB (main) · Kafka Connect · Cube
              │
              ├─ dagster.   ──► Dagster        ├─ bi.       ──► Superset
              ├─ lineage.   ──► Marquez web    ├─ storage.  ──► MinIO console
              ├─ catalog.   ──► Nessie         ├─ spark.    ──► Spark master (workers at /proxy/<id>)
              └─ lab.       ──► JupyterLab (profile lab)

Console pages summarize what spans the services, then deep-link into the tool that owns the detail.
Direct ports stay for scripts, CLIs, Cube's SQL API, the MCP server, and evaluations.
```

## What Changes

| Area | Module 10 | Module 11 |
| --- | --- | --- |
| Reaching a tool | remember its port (nine web interfaces) | a name under `novalake.localhost`, linked from every console page |
| "Which tables exist, and are they healthy?" | the contract file, Dagster, and DuckDB, side by side | the console catalog: one page per data asset |
| From a failed check to its cause | Dagster, then Marquez, then DuckDB, copying names | the asset page, with links to the run, the lineage, and the rejected rows |
| Measures and dashboards | Cube's REST API, Superset | the metrics page: owner, version, a `query_metric` form, and the dashboards that use each measure |
| What people and agents see | different tools | the same read tier (`PlatformTools`) |

## The Console

### Principles

- **Read-only by construction.** Every page gets its data from `PlatformTools`. There are no write endpoints and no free SQL. A test fails if the console calls anything outside the read tier.
- **Summaries and links, never a copy of a tool.** The console shows what spans services, and the tool that owns the detail shows the rest. Deep link formats live in one module (`platform_console/links.py`), built from the gateway names in `core/config.py`.
- **One design system.** It defines type, color, spacing, and components (sidebar, breadcrumb, status badges, tables, cards) as CSS tokens, before the pages are built. Every page uses it, with no page-specific styles. The `frontend-design` skill guides the visual direction.
- **Stable URLs.** Every asset, run, branch, and measure has its own address (`/datasets/silver.orders`, `/runs/<id>`, `/metrics/orders.revenue`), so a link can be shared and bookmarked.

### Pages

| Page | Shows | Links to | Read tools |
| --- | --- | --- | --- |
| Home | health of every service, last pipeline run and whether it published, failing checks, CDC lag | each tool; the run; the failing assets | `list_runs`, `get_run_status`, `get_asset_checks`, `get_ingestion_status`, service health endpoints |
| Catalog | every data asset by layer (Bronze, Silver, quarantine, Gold, model), with owner, version, and status; search | asset pages | `list_datasets` |
| Data asset | contract schema, keys, owner, version, freshness, latest checks, upstream and downstream, row count and sample on `main`, quarantine reasons (Silver) | Dagster asset, Marquez dataset, MinIO path | `describe_dataset`, `get_asset_checks`, `get_lineage`, `run_quality_check`, `get_rejections`, `query` (fixed sample only) |
| Runs | recent runs with status, branch, errors, and failed checks | Dagster run | `list_runs`, `get_run_status` |
| Branches | Nessie branches, and what a `run-*` branch changed | Nessie branch, the run | `list_branches` |
| Ingestion | connector state, replication slot, lag per table, Silver watermarks | Kafka Connect status | `get_ingestion_status` |
| Metrics | governed measures with description, owner, and version; a query form; dashboards that use each measure | Superset dashboards | `list_metrics`, `query_metric` |
| Governance | decision levels; the change policy of a path or change type | `docs/framework.md` | `get_change_policy` |

## Phases

### Phase 0 - Spike (decides ADR-023)

Answer the ADR's open questions with a throwaway Caddyfile:

1. Every interface on its subdomain:
   - Superset login and dashboards;
   - Dagster (including its live updates);
   - Marquez web;
   - MinIO console login;
   - Nessie UI;
   - Spark master and worker links;
   - JupyterLab (kernels and websockets).
2. The gateway port on this Windows host (80, or another default).
3. Deep link formats for a Dagster asset and run, a Marquez dataset, a Superset dashboard, a MinIO path, and a Nessie branch.
4. Latency of the home page's calls during a pipeline run.
5. Licenses in the projects' own repositories (Caddy, FastAPI, htmx).

Done when: the answers, and the interfaces that stay on their port if any, are recorded as an addendum to ADR-023, and it is accepted or rejected.

Result (2026-12-06): accepted. Every interface works on its subdomain, port 80 is free, the deep link formats are recorded, and every read call answers in under a second during a pipeline run. Changes for phase 1: Starlette instead of FastAPI (already in the image), Spark's reverse proxy for the worker UI, and the gateway image pinned to `caddy:2.11.9`. Details: the addendum to ADR-023.

### Phase 1 - Gateway, design system, and home

- Compose: the `gateway` service (`caddy:2.11.9`, `infra/gateway/Caddyfile`, loopback only), the `console` service (`dagster` image, repository mounted read-only, like `mcp`), and Spark's reverse proxy (`spark.ui.reverseProxy` on the master and the worker).
- Dependencies: `httpx` for Starlette's test client, and htmx pinned and vendored.
- `core/config.py`: the gateway names and port, with defaults in `.env.example`.
- `platform_console/`: the application, the layout (sidebar, breadcrumb, search box), the design system, and the home page.
- `platform_console/links.py`: deep links to every tool, with tests.
- A health script (`scripts/platform_health`) that checks every gateway route.

Done when: from a fresh stack, `http://novalake.localhost` shows the health of every service and opens every tool by name.

Result (2026-12-06): done.
- The home page answers in two panels, loaded on their own:
  - the last run, shown as a column of layers from the sources down to `main`, with the checks that need attention and links to them;
  - the health of each service.
- Every tool opens by name. A stopped tool (JupyterLab without the lab profile) gets a gateway page that says how to start it.
- `scripts/platform_health` checks 9 services and 8 routes from inside the network. JupyterLab is reported as off, not failed.
- The design system lives in `static/css/novalake.css`:
  - the lake as depth strata;
  - Atkinson Hyperlegible Next and Mono (OFL, vendored);
  - states always shown as a shape and a word.
- The `console` item type (L2) joins `governance/framework.yaml`.

### Phase 2 - Catalog and data asset pages

- The catalog with search, and one page per data asset (table above).
- Tests with a fake read tier: every page renders from the tool results, and links point where `links.py` says.

Done when: every published table has a page, and a failed check can be followed to its run, lineage, and rejected rows without typing a port.

Result (2026-12-06): done.
- **Catalog** (`/catalog`): lists every table the contract promises (31), by layer in the order data flows: Bronze, Silver, quarantine, Gold, model. Each table shows its owner, version, its row count in the last pipeline run, and the state that run left it in. Filtering by text and by layer updates the list in place, and every filter has its own URL.
- **Data asset page** (`/datasets/<layer>.<table>`). The contract part renders right away:
  - schema, constraints, and the Silver rule each constraint generates;
  - key or grain, references, and the job that writes the table.

  Four panels then load on their own:
  - **Checks:** the newest `novalake_pipeline` run that checked the table. Evaluation runs never publish, so they do not count. Each failed check links to the run, to the lineage, and to the rejected rows.
  - **On `main`:** row count, the last write against the contract's freshness window, the contract re-check, the table's folder in MinIO, and the first 10 rows.
  - **Rejected rows:** the counts by rule and raw examples (Silver and quarantine pages only).
  - **Lineage:** upstream and downstream tables and raw files.
- **Links into the console:** the home page's attention table and the search results now open the console page of each table.
- **SQL safety:** the queries are fixed text over contract names. A table outside the contract gets a 404 before any query runs.

### Phase 3 - Runs, branches, and ingestion

- The runs, branches, and ingestion pages.

Done when: a failed run, its branch, and its errors can be read in the console, and the CDC state matches `get_ingestion_status`.

Result (2026-12-07): done.
- **Runs** (`/runs`): the newest 30 Dagster runs, filtered by job. Each run shows its outcome, job, workspace (evaluations), Bronze source, start, and duration.
- **Run page** (`/runs/<id>`, or the 8-character prefix a run branch uses):
  - a headline that says whether the run published, and why it did not;
  - the errors, with the job's own exception first and Dagster's step failure as context;
  - the checks that failed or warned, with links to the table, Dagster, and Marquez (checks a workspace added are marked);
  - the steps by layer, the tables written with their rows and rejections, and where the run's branch went.
- **Branches** (`/branches`): `main` first, then every `run-*` branch a failed or unpublished run kept, with its run and the tables it changed (linked to their pages).
- **Ingestion** (`/ingestion`, `?ref=<branch>`): the fields of `get_ingestion_status` as they are:
  - the connector and its tasks;
  - the replication slot and the WAL it retains;
  - per table: the Kafka and Bronze offsets, the lag, and Silver's watermark.

  A `ref` must be an existing branch before the tool is asked.
- **Links from the home page:** the home page links its run and its Sources band to these pages.

### Phase 4 - Metrics and governance

- The metrics page with the `query_metric` form, and links from each measure to the dashboards that use it (read from `bi/dashboards`).
- The governance page.

Done when: a measure's value in the console matches its Superset tile, and the change policy of any path can be looked up.

Result (2026-12-07): done.
- **Metrics** (`/metrics`): the 15 governed measures of `list_metrics`, by cube, with description, owner, version, and the Superset dashboards that use each one.
- **Measure page** (`/metrics/<cube>.<measure>`):
  - a form that asks `query_metric` on `main`. It can show one value, a value per dimension of the measure's cube and its joins, or a value per period over a date range. Values read as counts, percentages, or amounts. Each answer shows the same call an agent would make, and every form has its own URL;
  - the dashboard tiles that use the measure. They come from `bi/dashboards`: a chart's metric is a member of a Cube view, and `list_metrics` names the measure behind it;
  - the Gold product columns it reconciles with (`semantic/reconciliation.yaml`), and the names it is asked for in Cube and in the views.
- **Matches Superset:** the eight number tiles of the reference dashboards return the same values as the console, to the cent.
- **Governance** (`/governance`):
  - the decision levels, L0 to L4, with the change types each one decides, and the boundaries no level allows. They come from `governance/framework.yaml`;
  - a lookup of any path or change type through `get_change_policy`: item type, level, owner, what must change together, the version bump, and what enforces it.
- **Files the console reads:** `bi/dashboards`, `semantic/reconciliation.yaml`, and `governance/framework.yaml`. They are definitions in the repository that no service owns; platform data still comes only from the read tier.

### Phase 5 - Framework and documentation

- `governance/framework.yaml`: the item type `console` (L2) and the change type `new_console_page` (L2); render `docs/framework.md`.
- CLAUDE.md: the layout, the commands, and the console's rules.
- This document rewritten as the module's architecture, `docs/evolution.md`, and the D2 diagrams.

## Definition of Done

- A scripted demo:
  1. Start the stack and open `http://novalake.localhost`.
  2. Run the pipeline with an injected fault and follow it from the home page to the failed check, its run in Dagster, its lineage in Marquez, and the rejected rows.
  3. Open a measure and its dashboard.

  No step needs a port.
- ADR-023 accepted, with the spike addendum.
- CI: console page tests, the read-tier test, deep link tests, and framework tests.

## Risks

- **An interface does not work behind the gateway.** Mitigation: tested in phase 0. It stays on its port, and the console links to it there.
- **Deep links break when a tool is upgraded.** Mitigation: one module for links, tests against the pinned versions, and `platform_health` opening each one.
- **The console grows into a copy of the tools.** Mitigation: the "summaries and links" principle, written into the `new_console_page` change type.
- **Slow pages when a service is slow or down.** Mitigation: timeouts per call, and partial pages (htmx) that load each panel on its own and show which service failed.
- **Design quality.** Mitigation: the design system comes first (phase 1), and every page uses only its components.
