# Module 11 - Platform Gateway and Console

Module 11 gives people what the MCP server gives agents: one place to answer the questions that span the platform's services, and one address to reach every tool. Microsoft Fabric, Databricks, and Snowflake do this with a workspace shell around a catalog. NovaLake does it with two components:

- a **gateway** that gives every web interface a name instead of a port;
- the **NovaLake Console**, a web application built on the same read tools as the MCP server.

Phase 6 turned the console into a place to work end to end. It added:

- **environments** (`dev`, `uat`, `main`), each pairing a git branch with a Nessie branch;
- **features**, with their own code and data;
- **promotion** of code through pull requests;
- **actions**, each confirmed by the person and recorded as a Dagster run;
- **editor links** to the file and line that define a detail;
- **charts**.

Phase 7 added a **wiki**: the repository's documentation, read from the chosen environment's tree, with one guide per tool.

Rationale and alternatives: ADR-023 (the gateway and the console, and its amendment for the wiki) and ADR-024 (environments and actions) in `docs/decisions.md`, with the spike results in their addenda. The phase plans and their results: `module_11_phase_6_environments.md` and `module_11_phase_7_wiki.md`.

```
Browser ──► Gateway: Caddy 2.11.9 on the host loopback, port 80 (*.novalake.localhost)
              │
              ├─ novalake.localhost ──► NovaLake Console (platform_console: Starlette, Jinja2, htmx 2.0.11)
              │                           │ reads, in process: platform_mcp.tools.PlatformTools (read tier only),
              │                           │   on the environment chosen in the top bar
              │                           ▼
              │          contract · Dagster · Marquez · Nessie · DuckDB · Kafka Connect · Cube
              │                           + definitions as files: bi/dashboards, semantic/reconciliation.yaml,
              │                             governance/framework.yaml, governance/environments.yaml
              │                           │
              │                           │ actions: a confirmed request, launched as a novalake_ops run
              │                           ▼
              │          Dagster ──► novalake_ops code location on the host (platform_ops.server, port 4266)
              │                        git worktrees · gh pull requests · Nessie branches · Kafka Connect
              │                        · novalake_pipeline runs of an environment's partition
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
| "Is the platform healthy, and did the last run publish?" | Dagster, then each service on its own | the home page: the last run as a flow from the sources through Bronze, Silver, and Gold and the model to the environment's branch, the checks that need attention, how long the recent pipeline runs took, and the health of every service |
| "Which tables exist, and are they healthy?" | the contract file, Dagster, and DuckDB, side by side | the catalog, and one page per data asset, with its row counts and freshness over time and its lineage one step up and down |
| From a failed check to its cause | Dagster, then Marquez, then DuckDB, copying names | the run page: the job's error, the failed check, a timeline of the steps, and links to Dagster, the lineage, and the rejected rows on the run's branch |
| Measures and dashboards | Cube's REST API, Superset | the metrics pages: owner, version, a `query_metric` form with a chart, the dashboard tiles that use each measure, and the Gold columns it reconciles with |
| "Who decides this change?" | `docs/framework.md`, or `get_change_policy` for agents | the governance page: levels, change types, and a lookup of any path or change type |
| Where a change lives before production | an evaluation run that never publishes, or nowhere | a feature, then `dev`, then `uat`, each with its own code and data |
| How a change reaches production | a pull request into `main`, then the next scheduled run | pull requests from a feature to `dev` to `uat` to `main`, with a run in each environment that must pass before the next promotion |
| What a person can do from the console | (no console) | read any environment, and six confirmed actions recorded in Dagster |
| From a table, a check, or a measure to its code | search the repository | "Change this" panels: the files and lines that define it, opened in the editor, with the files that change together |
| How to use a tool here, and its good practices | `CLAUDE.md`, the ADRs, and the module documents, read on GitHub or in an editor | the wiki: the documentation of the chosen environment, one guide per tool with its health, search, and an Edit link |
| What people and agents see | different tools | the same read tier (`PlatformTools`) |

## Components

| Component | Where | What it does |
| --- | --- | --- |
| Gateway | `infra/gateway/Caddyfile`, service `gateway` (`caddy:2.11.9`) | One name per web interface under `NOVALAKE_GATEWAY_DOMAIN`, bound to `127.0.0.1:80` only. Routes match `core.config.GATEWAY_ROUTES`. A stopped tool gets a page that says how to start it |
| Console | `platform_console/`, service `console` (`dagster` image, repository mounted read-only) | Starlette application, server-rendered with Jinja2; panels load on their own with htmx (vendored) |
| Read tier | `platform_console/read_tier.py` | The only access to platform data: the read tools of the MCP server, in process. Anything else (`launch_run`, Nessie writes) raises `NotAReadTool` |
| Environments | `governance/environments.yaml`, `core/environments.py`, `platform_console/environment.py` | `main`, `uat`, `dev`, and features: each a git branch, a Nessie branch of the same name, a lineage namespace, and a worktree. The page's environment comes from `?env=`, then a cookie, then `main` |
| Operate tier | `core/actions.py`, `platform_console/operate.py` | The closed list of six actions as data: parameters, validation, the confirmation text, and the run config. The console's only launch: a `novalake_ops` run |
| Ops code location | `platform_ops/` (`server.py`, `definitions.py`, `operations.py`, `environments.py`) on the host | Carries out each action with git, `gh`, Nessie, Dagster, and Kafka Connect, with the person's own credentials, and records the outcome as run tags |
| Development | `platform_mcp/sources.py` (`locate_source`), `platform_console/develop.py`, `platform_console/sql.py` | The files and lines that define a table, a check, or a measure, as `vscode://` links into the project checkout or a feature's worktree; one read-only `SELECT` on the chosen environment |
| Charts | `platform_console/charts.py`, `platform_console/templates/_charts.html`, `platform_console/static/js/console.js` | Charts as data, drawn on the server with a table view each; a run's timeline; the one-step lineage graph; tooltips, the command palette, and the theme toggle |
| Deep links | `platform_console/links.py` | Every link into Dagster, Marquez, Superset, MinIO, Nessie, Spark, and the editor, built from the gateway names; formats confirmed on the pinned versions |
| Health | `platform_console/health.py`, `scripts/platform_health` | Each service's health endpoint and each gateway route. JupyterLab without the `lab` profile is reported off, not failed |
| Wiki | `platform_mcp/docs.py`, `platform_console/wiki.py`, `docs/tools/` | Reads `README.md` and `docs/` from the environment's tree (`list_docs`, `read_doc`, `search_docs`), renders it with `markdown-it-py`, and rewrites its links; one guide per tool |
| Design system | `platform_console/static/css/novalake.css`, Atkinson Hyperlegible Next and Mono (OFL, vendored) | Tokens and components every page uses, on a light and a dark theme; no page-specific styles |

## The Console

### Principles

- **Reads only through the read tier.** Every page gets platform data from `ReadTier`, which exposes only the MCP read tools. Queries over the data are fixed text over contract names, plus the SQL page's one `SELECT`, guarded by the `query` tool like an agent's. A table outside the contract, a run id that is not one, a measure outside the semantic model, an environment that does not exist, or a branch that does not exist gets a 404 before any tool is asked. `tests/test_platform_console.py` fails if the console imports a writer.
- **Changes only through confirmed actions.** An action is one of the closed list of `core/actions.py`. Each has a confirmation page that says exactly what will change. A confirmed action becomes a `novalake_ops` run, which the host carries out and Dagster records. The console process changes nothing itself.
- **Every page names its environment.** The top bar's selector chooses it and names it; in production a state beside it says so. Outside production a band under the top bar also names it and says the numbers are previews.
- **Data never moves between environments.** No action merges a git branch, or a Nessie branch, into an environment. Promotion opens a pull request, and merging it stays a person's act. A promotion opens only when the source's latest pipeline run passed at the promoted commit.
- **Summaries and links, never a copy of a tool.** The console shows what spans services, and the tool that owns the detail shows the rest. Deep link formats live only in `links.py`.
- **Definitions as files, data through the read tier.** The console reads four repository files that no service owns:
  - `bi/dashboards`: which dashboard tiles use a measure.
  - `semantic/reconciliation.yaml`: which Gold column a measure reproduces.
  - `governance/framework.yaml`: the levels and change types.
  - `governance/environments.yaml`: the environments and their promotion order.

  Everything about the platform's data and runs comes from the read tier.
- **A slow or stopped service fails only its panel.** Pages are shells whose panels load on their own; a failed panel names the service and says why. Without the `novalake_ops` location, action pages say how to start it.
- **Stable URLs.** Every asset, run, branch, feature, measure, query, policy lookup, and action has its own address, with `?env=` for the environment, so a link can be shared.

### Pages

| Page | Shows | Links to | Read tools |
| --- | --- | --- | --- |
| Home `/` | the environment's last pipeline run as layers from the sources down to its branch, whether it published, the checks that need attention, the CDC feed, and the health of every service | the run, each table, each tool | `list_runs`, `get_run_status`, `get_ingestion_status`, health endpoints |
| Catalog `/catalog` | the 31 tables the contract promises, by layer in the order data flows, with owner, version, rows, and the state the last run left; filters by text and layer | asset pages | `list_datasets`, `list_runs`, `get_run_status` |
| Data asset `/datasets/<layer>.<table>` | contract schema, constraints and their Silver rules, keys, references, the job; panels: latest checks, the table on the environment's branch (rows, freshness, contract re-check, sample), row counts and freshness over time with the publishes, rejected rows (`?ref=` for a kept run branch), the lineage graph one step up and down, and where the table is defined | Dagster asset and check, Marquez dataset, Nessie entry, MinIO folder, the editor | `describe_dataset`, `get_asset_checks`, `run_quality_check`, `query` (fixed sample), `get_table_history`, `get_rejections`, `get_lineage`, `locate_source` |
| Runs `/runs`, `/runs/<id>` | recent runs by job, with their durations as a chart; a run's outcome as a headline, the job's errors first, failed and warning checks, its steps as a timeline by layer, tables written, and where its branch went. Both pages refresh every 5 seconds while a run runs | Dagster run and check, Marquez dataset, the rejected rows, the kept branch | `list_runs`, `get_run_status` |
| Features `/features` | each environment on the way to production, with its last run and whether it can be promoted; each feature with its branch, its runs, its changes against its environment, and its promotion state; agent workspaces as features an agent owns | the runs, the pull requests, the actions | `list_environments`, `get_run_status` |
| Actions `/actions/<action>` | the confirmation page: what will change, then the result page: the `novalake_ops` run and its outcome | the run in Dagster, the pull request | `get_run_status` |
| Branches `/branches` | the environments' branches, then every `run-*` branch a run kept, with its run and the tables it changed | the run, the tables, Nessie | `list_branches`, `list_runs` |
| Ingestion `/ingestion` | connector and tasks, replication slot and retained WAL, Kafka and Bronze offsets, lag, and Silver watermarks; `?ref=` for a kept branch | the Bronze tables | `get_ingestion_status`, `list_branches` |
| SQL `/sql` | one read-only `SELECT` on the chosen environment, up to 200 rows; a refused query says why | the tables it names | `query` |
| Metrics `/metrics`, `/metrics/<cube>.<measure>` | governed measures by cube; a measure's value as one value, by a dimension, or by period with a chart, and the equivalent `query_metric` call; the dashboard tiles that use it; the Gold columns it reconciles with; where it is defined | Superset dashboards, Gold asset pages, the reconciliation asset, the editor | `list_metrics`, `query_metric`, `locate_source` |
| Source `/source?target=` | the files and lines that define a table, a check, or a measure, its item type and level, and the files that change with it | the editor, in the project checkout or the feature's worktree | `locate_source` |
| Governance `/governance` | decision levels with their change types, the boundaries no level allows, and the policy of any path or change type | the change types | `get_change_policy` |
| Wiki `/wiki`, `/wiki/<path>` | the documentation of the chosen environment (`README.md` and `docs/`), read from its tree: a page tree by folder and `.order`, the rendered page with anchors and its table of contents, links between pages and to repository files, diagrams; full-text search (`/wiki?q=`) | the editor (the project checkout, or the feature's worktree), the file and its history on the repository host | `list_docs`, `read_doc`, `search_docs` |
| Search `/search`, palette (Ctrl+K) | pages, tables, and measures by name or description, and wiki pages (palette) | asset and measure pages, Dagster, Marquez, Nessie, wiki pages | `list_datasets`, `list_metrics`, `search_docs` |

### Actions

| Action | What it changes | Recorded as |
| --- | --- | --- |
| Create a feature | a git branch and worktree, and a Nessie branch forked from the environment features start from (`dev`) | a `novalake_ops` run |
| Run the pipeline | a `run-<id>` branch, and the environment's or feature's data if every blocking check passes | a `novalake_ops` run, and the `novalake_pipeline` run of the environment's partition it launches |
| Open a promotion pull request | a pull request into the next environment's git branch | a `novalake_ops` run, and the pull request |
| Delete a feature | its worktree, its Nessie branch, and its git branch once merged (irreversible) | a `novalake_ops` run |
| Delete a run branch | one `run-*` Nessie branch, once its failure is diagnosed (irreversible) | a `novalake_ops` run |
| Resume the CDC connector | the Debezium connector's state | a `novalake_ops` run |

The host validates each request again before it acts. Merging a pull request, pushing to `main`, and moving data between environments are never actions.

### Design System

The concept is the lake as depth: sources at the surface, layers going down, and the environment's branch as the lakebed every reader stands on. The home page draws the last run as a flow through those layers: the pipe breaks after the layer that failed, and the environment's branch lights up when the run published. Under it, a panel charts how long the environment's recent pipeline runs took (`/panels/recent-runs`), beside the services and their icons, and the governance page draws the decision levels the same way, from observing at the surface to architecture at the bed.

- **Color** carries layer (sources, Bronze, Silver, quarantine, Gold, model) and state; type carries everything else.
- **States always pair a shape with a word** (a dot for passed, a triangle for a warning, a diamond for failed, a ring for idle), so no state depends on color alone.
- **Type:** Atkinson Hyperlegible Next for text and Atkinson Hyperlegible Mono for identifiers (tables, checks, runs, measures).
- **Charts:** drawn on the server from data, with positions in percent of the plot. One series uses the accent. Groups use the eight `--series-*` slots in a fixed order, validated for color vision deficiencies on both themes. Every chart has a table view, and hover or keyboard focus shows each value.
- **Themes:** light and dark, following the system or the person's choice; every color token has a dark step.
- **Icons:** one line icon per section, layer, and service, drawn in `platform_console/static/css/icons.css` as SVG masks in the text's color, so they follow the theme. An icon always sits beside its word, never alone.
- **Components:** sidebar (the "Run the pipeline" action, which opens its confirmation page, then the sections grouped by what a person comes to do: Data, Operations, Changes, Reference; then the tools), top bar with the search in the middle and the environment selector, breadcrumb, search and palette, panels, data tables, chips, check lists, run headers and timelines, branch and feature cards, level badges, confirmation pages, charts, and form fields. Pages use only these.
- **Responsive and accessible:** the layout works from a phone (375 px; wide tables scroll inside their own frame) to a desktop, with visible focus, reduced motion respected, and forced colors supported.

## Governance (ADR-021)

| Item or change | Level | Version bump |
| --- | --- | --- |
| Item type `console` (`platform_console/*`) | L2 | none |
| `new_console_page` | L2 | none |
| Item type `platform_operations` (`platform_ops/*`) | L2 | none |
| Item type `console_actions`, change type `new_console_action` | L4 | none |
| Item type `environments`, change type `environment_change` (`governance/environments.yaml`) | L4 | none |
| A new read tool (`new_read_tool`), such as `locate_source` or `get_table_history` | L2 | none |
| A new tool behind the gateway (`infra/gateway/Caddyfile`, `GATEWAY_ROUTES`) | L4 (`new_technology`) | none |

A new console page reads platform data through the read tier, links to the tool that owns each detail, uses only the design system, and comes with a test that uses fake read tools. Data a page needs that no read tool gives is a `new_read_tool` first. A new action changes what people can do to the platform, so it is L4: an ADR amendment, its confirmation text, and its run in `novalake_ops`. What changes together and what enforces each change is in `docs/framework.md`, generated from `governance/framework.yaml`.

## Demo

### Reading the platform

With the stack up (`.\scripts\run_job.ps1 up`), every step opens by name, without a port:

1. Open http://novalake.localhost: the home page shows the last pipeline run layer by layer, the checks that need attention, how long the recent runs took, and every service.
2. Inject a fault: `.\scripts\run_evals.ps1 -Agent baseline -Scenarios invalid_values_payments -Keep`. About 20% of payments arrive with a `payment_status` the contract does not allow. The evaluation run never publishes, and `-Keep` keeps its branch.
3. Open **Runs**, then the evaluation run. The page says it never publishes, lists the `no_rejected_rows` warning on `quarantine.payments`, shows the steps on a timeline, and links to the check in Dagster, the lineage in Marquez, and the rejected rows on the run's branch: counts by the rule they failed, with the raw records.
4. Open **Metrics**, then `orders.revenue`: its value on `main` equals the Revenue tile of the Sales dashboard, which the page links to.
5. Open **Governance** and look up `semantic/model/cubes/orders.yml`: changing what a measure computes is L3, decided by the data owner, with a major version bump.

### From a feature to production

This is the Definition of Done of phase 6. It needs the ops code location on the host (`python -m platform_ops.server`), the environment worktrees (`python -m platform_ops.environments init`), `dev` and `uat` pushed to the remote, and `gh` signed in:

1. Choose `dev` in the top bar. In **Features**, create `feature/x`: a `novalake_ops` run creates the git branch, its worktree, and its Nessie branch from `dev`.
2. Choose `feature/x`, open `gold.daily_revenue`, and open its job in the editor from **Change this table**. The link opens the feature's worktree.
3. Change the job, commit in the worktree, and run the pipeline on the feature. Follow the run's timeline and checks live, then the table's rows on the feature in its asset page and in **SQL**.
4. Open the promotion pull request into `dev`. After a person merges it, run `dev`: the run action moves `dev`'s worktree to the merged commit first, and for `main` it also reloads Dagster's code location. Then promote to `uat` and to `main` the same way. Each environment publishes only after its own run passed, and each promotion opens only when the source's latest run passed at the promoted commit.
5. Choose each environment in turn. `main`'s data changed only after `main`'s run. Marquez shows each environment's namespace, and the metric pages show each environment's measures as previews outside production. Every action appears in Dagster as a `novalake_ops` run.

## Guarantees and Limits

- **Guarantees:**
  - The console reads platform data only through the read tier, and its container mounts the repository read-only.
  - It changes the platform only through the six actions. Each runs as a `novalake_ops` run, after the person confirms, and the host validates it again.
  - No action merges code or moves data between environments. Production changes only when a person merges a pull request into `main` and `main`'s own run passes its blocking checks.
  - People and agents see the same facts, because both read through the same tools. Agents get no operate tier.
  - Every value a measure page shows comes from `query_metric`. On `main`, the eight number tiles of the reference dashboards return the same values as the console, to the cent.
  - The gateway listens only on the host loopback.
- **Limits:**
  - There is no authentication. The console and the gateway are for a local, single-user platform, and its actions are acceptable only there. Remote use needs authentication first. The tools behind the gateway keep their own logins (Superset, MinIO).
  - Actions need the `novalake_ops` code location running on the host. Pull requests need a remote and `gh` signed in.
  - Editor links need the host paths that `run_job up` passes (`NOVALAKE_HOST_PROJECT_DIR`, `NOVALAKE_HOST_ENVIRONMENTS_DIR`). They open the project checkout, or a feature's worktree; environment worktrees are never edited.
  - The console summarizes; it never replaces a tool. The full lineage graph, the asset graph, dashboards, and file browsing stay in Marquez, Dagster, Superset, and MinIO.
  - Only the runs pages refresh on their own while a run runs. Other pages read when they load.
  - The wiki on an environment shows its documentation as of that environment's worktree: a page changes there after its promotion and the environment's next run. Pages with raw HTML show it as text.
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
| 6.0 Spike | Spark, DuckDB 2.0, and Cube read and write any Nessie branch, slashes included; Dagster 1.13 keeps assets and checks apart per dynamic partition; a code location on the host runs git and `gh`. ADR-024 accepted |
| 6.1 Environments | `governance/environments.yaml`; every asset and check partitioned by `novalake_env`; each run executes its environment's worktree and publishes into its branch; one lineage namespace and one Cube cache per environment; Bronze rebuilds from the topic after the delete retention; the environment selector |
| 6.2 Actions and features | `core/actions.py`, the `novalake_ops` code location on the host, confirmation and result pages, the features page, promotion gated on the source's latest run at the promoted commit; the platform's code location loads from `main`'s worktree |
| 6.3 Development | The read tool `locate_source`, editor links in the project checkout or a feature's worktree, the SQL page |
| 6.4 Visual pass | `get_table_history`, step timings, and direct lineage in the read tools; charts with table views, a run timeline, a lineage graph, live runs pages, the command palette, the dark theme |
| 6.5 Framework and docs | Item types `environments`, `console_actions`, and `platform_operations`, change types `environment_change` and `new_console_action`, `CLAUDE.md`, this document, `docs/evolution.md`, diagrams |
| 7.1 Documentation read tools | `list_docs`, `read_doc`, and `search_docs` over an environment's tree, with path guards and size limits (21 read tools) |
| 7.2 Wiki pages | `/wiki`: page tree, rendering, rewritten links, images, table of contents, search, Edit and History links, the palette; versioned static files |
| 7.3 Tool guides | Sixteen guides in `docs/tools/` and their index; the service's health on its guide; tests for coverage, sections, and every reference in `docs/` |
| 7.4 Framework and docs | ADR-023 amendment, the guide convention in `CLAUDE.md` and the framework, this document, `docs/evolution.md`, the roadmap, the README, diagrams |
