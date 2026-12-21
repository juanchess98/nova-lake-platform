# NovaLake Platform Evolution

This document tells the story of the platform: what it looks like today, how it got here, and why each tool joined. The module documents in `docs/architecture/` describe each step in detail, and the ADRs in `docs/decisions.md` record each decision. This page connects them, so a reader can see the product grow and the value each addition brought.

It is a living document. Every module updates it (see "Keeping This Document Current").

## Current Platform (Module 12)

### Components

![NovaLake platform: control plane, data plane, and platform services](diagrams/platform.svg)

Source: `docs/diagrams/src/platform.d2` (D2). Regenerate with `.\scripts\render_diagrams.ps1` or `./scripts/render_diagrams.sh`.

| Layer | Component | Role | Since |
| --- | --- | --- | --- |
| Specification | Data contract (`metadata/datasets.yaml`) | Schemas, keys, constraints, owners, freshness, and versions that the pipeline enforces | 1 (documentation), 6 (enforced) |
| Specification | Pipeline registry (`core/pipeline.py`) | Which job reads and writes which tables, and their checks | 4 |
| Specification | Semantic model (`semantic/model`) | Governed measures (description, owner, version), joins from the contract relationships, and flat views for BI | 10 |
| Specification | Environments (`governance/environments.yaml`) | `main`, `uat`, `dev`, and features: each a git branch (code, in its own worktree) paired with a Nessie branch (data), a lineage namespace, and a promotion order | 11 |
| Orchestration | Dagster | Asset graph, checks, run history, freshness, schedules; every asset and check partitioned by environment | 4 (environments in 11) |
| Orchestration | `novalake_ops` code location (host) | Carries out the console's confirmed actions with git, `gh`, Nessie, Dagster, and Kafka Connect: features and their worktrees, pipeline runs, promotion pull requests; each recorded as a run. Runs the daily backup (`novalake_backup`): dumps, copies, verifies in temporary containers, keeps seven | 11 (backups in 12) |
| Operations | Health, incidents, and alerts | `get_environment_health` judges each environment by the contract's freshness; `diagnose_run` and `list_incidents` explain failed runs with the evaluations' rules; the sensor `novalake_alerts` reports each problem of `main` once, to a webhook if one is set | 12 |
| Compute | Spark 3.5 | Batch transformations, including the dimensional model (`novalake.model`: facts and dimensions); the only writer | 1 (model in 10) |
| Compute | DuckDB | Interactive, read-only queries on any branch | 5 |
| Table format | Apache Iceberg | ACID tables, snapshots, schema evolution | 1 |
| Catalog | Project Nessie (Iceberg REST) | Table metadata with Git-like branches | 3 (REST in 5) |
| Storage | MinIO | S3-compatible object storage for table files | 2 |
| Operational store | PostgreSQL | `ops` schema (the source of record since 8), Nessie, Dagster, Marquez, and Superset state | 3.5 |
| Ingestion | Debezium + Kafka (KRaft) | Change data capture from `ops`: one compacted topic per table, merged incrementally into Bronze | 8 |
| Observability | OpenLineage + Marquez | Open lineage events and graph | 6 |
| Semantic layer | Cube | Serves the governed measures over the model of any environment (read-only, through DuckDB; `main` is production) by REST and the Postgres protocol; `semantic/reconciliation` checks them against Gold after every publish | 10 |
| BI | Apache Superset | Three reference dashboards on Cube's views, kept in `bi/dashboards` and imported at every start | 10 |
| Access for people | Gateway (Caddy) | One name per web interface under `novalake.localhost` (Dagster, Marquez, Superset, MinIO, Nessie, Spark, JupyterLab), on the host loopback | 11 |
| Access for people | NovaLake Console | Pages over the MCP read tier, on the environment chosen in the top bar: home, catalog and a page per data asset with its history and lineage graph, runs with a timeline, features, branches, ingestion, SQL, measures with a query form and chart, governance, and a wiki of the environment's documentation; each links into the tool that owns the detail, and into the editor at the line that defines it. Six confirmed actions run as `novalake_ops` runs | 11 |
| Agent access | NovaLake MCP server | Twenty-five read-only tools over the contract, environments, runs and table history, checks, lineage, branches, quarantine, DuckDB, the CDC feed, the change policy, where a detail is defined (`locate_source`), the governed measures (`list_metrics`, `query_metric`), and the documentation (`list_docs`, `read_doc`, `search_docs`) | 7 (CDC in 8, policy with ADR-021, measures in 10, environments, sources, history, and documentation in 11) |
| Agent access | Branch-write MCP server (`novalake_write`) and agent workspaces | Agents change code in their own git worktree on `agent/<id>`; tools run its tests, validate it with a pipeline run that never publishes, and commit a validated proposal | 9 |
| Agent access | Agent evaluations (`evals/`) | Scored diagnoses of injected faults (raw files or the live CDC feed), code fixes of injected bugs, data product builds from the contract, escalations, and business questions answered with governed measures | 7 (fixes and builds in 9, questions in 10) |
| Engineering | pytest, ruff, GitHub Actions, `CLAUDE.md` | Self-verification for humans and coding agents | 3.5 |

### Data Flow of One Run

```mermaid
flowchart LR
    ops["Postgres ops"] -->|"Debezium: WAL changes"| kafka["Kafka topics<br/>novalake.ops.*"]
    kafka -->|"Bronze: MERGE new events,<br/>offsets on the branch"| bronze["novalake.bronze.*"]
    raw["raw CSV<br/>(evaluations, CLI)"] -.->|"Bronze: full load"| bronze
    bronze -->|"Silver: changed keys only,<br/>contract rules, references"| silver["novalake.silver.*"]
    bronze -->|"rejected rows + reasons"| quarantine["novalake.quarantine.*"]
    silver -->|"Gold: build data products"| gold["novalake.gold.*"]
    silver -->|"Model: facts and dimensions"| model["novalake.model.*"]
    gold -->|"all blocking checks passed"| main["Nessie main<br/>(what readers see)"]
    model --> main
    main -->|"model tables, read-only"| cube["Cube<br/>governed measures"]
    cube -->|"reconciliation:<br/>measures = Gold"| main
    cube -->|"SQL API"| superset["Superset dashboards"]
    cube -->|"query_metric"| agents["Agents (MCP)"]
```

1. Dagster starts a run for one environment (`main`, `uat`, `dev`, or a feature: the run's partition), runs that environment's code from its worktree, and creates the Nessie branch `run-<run id>` from the environment's branch.
2. Bronze jobs read the Kafka events that arrived since the offsets stored on the branch and `MERGE` them into Bronze by key (deletes are kept as marked rows), then store the new offsets on the branch. Evaluation and CLI runs load the raw CSV files instead. Every Bronze table checks its columns against the contract, and CDC tables check that the connector runs.
3. Silver jobs recompute only the keys whose rows or parent rows changed since their watermark, standardize types, apply the rules generated from the contract plus cross-column and reference rules, and send rejected rows to quarantine with their reasons.
4. Gold jobs build six data products from Silver, and model jobs build the dimensional model (four facts, three dimensions) from Silver.
5. Every table is checked after it is written (row counts, keys, schema against the contract, KPI ranges). A failed blocking check stops everything downstream, and a failed job logs its error to the run.
6. If every check passed, `catalog/publish` merges the branch into the environment's branch (`main` for production) in one atomic commit. Otherwise the environment is unchanged and the branch stays for diagnosis. After the merge, `semantic/reconciliation` asks Cube, on the same environment, for every measure that a Gold product also computes and fails if any row differs.
7. Each job reports what it read and wrote to Marquez, with schemas, snapshots, and check results.
8. An operator, human or agent, diagnoses the run through the MCP tools: run status and errors, failed checks, quarantine, source files, ingestion lag and connector state, lineage, and the branch's data.
9. An agent that fixes the cause, or builds a new data product, does it in its own workspace. Its validation is the same run on its code (`novalake_eval`, tag `novalake/workspace`), which never publishes. A validated change becomes a proposal commit on `agent/<id>`, and a human publishes it as a pull request.
10. People read the measures in Superset dashboards, and agents answer business questions with `query_metric`: both through Cube, both from `main`, so they see the same numbers.
11. People follow all of it in the console at http://novalake.localhost, on the environment they choose: the run and whether it published, the failed check and its rejected rows on the run's branch, the CDC feed, and the measures. Each page reads through the same tools agents use and links into the tool that owns the detail.
12. A change reaches production through environments: a person creates a feature from `dev`, changes its code in the feature's worktree, runs it on the feature's own data, and opens a promotion pull request into `dev`, then `uat`, then `main`. Each action is a confirmed `novalake_ops` run. Each environment rebuilds its data with its own run after the merge, and a promotion opens only when the source's latest run passed at the promoted commit.
13. Between runs the platform watches itself: the production refresh runs at 06:00 UTC without a person, `novalake_alerts` reads `main`'s health every five minutes and reports a run that did not publish, stale data, or a stopped feed once, and `novalake_backup` backs up and verifies the data at 08:00 UTC.

## Evolution at a Glance

![The platform growing from Module 1 to Module 12. Green components arrived in the module shown.](diagrams/evolution.gif)

| Module | Question it answered | Added | Value | What it made possible |
| --- | --- | --- | --- | --- |
| 1. Lakehouse Foundation | Can we run an end-to-end analytical flow locally? | Spark, Iceberg, medallion layers, synthetic data, six Gold products | A working, reproducible lakehouse | Everything else: a real pipeline to improve |
| 2. Storage Evolution | Can compute and storage scale apart? | MinIO (S3 API) | Tables live in object storage, as in the cloud | Multiple engines and services sharing the same files |
| 3. Catalog & Metadata | Who knows which tables exist and where? | Project Nessie | A dedicated catalog with history and branches | Branch-based isolation (Module 5) |
| 3.5 Agent-Ready Baseline | Can the repository verify itself? | Quarantine, persistent catalog, tests, CI, `CLAUDE.md` | Bad data is visible, not dropped; every change is tested | Safe, fast iteration for humans and coding agents |
| 4. Asset Orchestration | What exists, what depends on what, what failed? | Dagster, pipeline registry, table checks | A graph with run history and quality status per table | Blocking checks, and one place to observe the platform |
| 5. WAP & DuckDB | Can a bad run be kept away from readers? | Nessie Iceberg REST, write-audit-publish, DuckDB | `main` only receives validated data; a second engine reads it | Safe experimentation in branches; light read path for agents |
| 6. Contracts & Lineage | Is the specification enforced, and can we trace data? | Contract format 2, schema checks, contract versioning, OpenLineage, Marquez | One enforced specification; lineage as open data | Machine-readable context for agents (Module 7) |
| 7. MCP Server & Agent Operator | Can an agent diagnose a failed run, and how well? | MCP server with read-only tools, fault-injection evaluations, job errors in the run log | Agents operate through bounded tools; their accuracy is measured | Branch-scoped write access with human approval (Module 9) |
| 8. CDC Ingestion | Can the lakehouse follow the operational database, and say how far behind it is? | Postgres as the source, Debezium, Kafka (KRaft), incremental Bronze `MERGE` and incremental Silver, ingestion health checks and MCP tool | Updates and deletes arrive as changes; runs process only what changed; lag is visible | Streaming analytics on the same feed (Module 13); agents that diagnose ingestion |
| 9. Agent Builder & Operator | Can an agent change the platform safely: fix a failure, build a data product? | Agent workspaces (git worktrees), the branch-write MCP server, workspace runs that never publish, validated proposals, code-fix and product build evaluations | Agents go from diagnosis to a validated change; every proposal names the run that validated it; humans still merge | Agent-built products on the streaming feed (Module 13); measuring agents on changes, not only answers |
| 10. Semantic Layer and BI | Do people and agents get the same number for the same business question? | Dimensional model (`novalake.model`), Cube with governed measures, reconciliation with Gold, Superset dashboards, `list_metrics` and `query_metric`, business question evaluations | Measures defined once, versioned, and owned; dashboards and agents read the same numbers, and those numbers match Gold after every publish | New questions answered by combining existing measures and dimensions, without a new job |
| 11. Platform Gateway and Console | Can people find and follow what spans the platform's services, the way agents do through MCP, and take a change from a feature to production in one place? | Caddy gateway with one name per tool, the NovaLake Console (Starlette, Jinja2, htmx) over the MCP read tier, a design system with charts and a dark theme; environments (`dev`, `uat`, `main`) and features pairing git and Nessie branches; six confirmed actions run by the `novalake_ops` code location; editor links and a SQL page | No ports to remember; from the home page to a failed check, its run, its lineage, its rejected rows, and the line that builds it in a few clicks; a change runs on its own data in each environment before production, and every action is a recorded run | Pages for new capabilities (streaming lag, agent proposals) that reuse the read tier and the design system; agent workspaces promoted like any feature |
| 12. Reliable Operations | Can the platform run without a person, and say when it cannot be trusted? | Health judged by the contract, the schedule on by default, restart policies, a WAL heartbeat and limit, topic ids in Bronze, `diagnose_run` and incidents, alerts, `compare_data`, verified backups | The data refreshes on its own; old data, a failed run, or a stopped feed is said once, with its cause; a change's effect on the data is visible before promotion; the data can be recovered | Near-real-time products (Module 13) on a platform that already runs unattended |

## The Story, Module by Module

### Module 1: Lakehouse Foundation

![Module 1: Lakehouse Foundation: the platform after this module, with its additions in green](diagrams/evolution/m1.svg)

- **Starting point:** nothing. The goal was a realistic analytical flow that anyone can run on a laptop.
- **Added:** a deterministic commerce data generator (six entities), Spark jobs for raw -> Bronze -> Silver -> Gold, Apache Iceberg tables, and shared helpers (`core/config.py`, `core/spark.py`). The contract existed as documentation.
- **Why these tools:** Iceberg is an open table format with ACID writes, snapshots, and schema evolution, readable by many engines (ADR-001). The medallion layers separate raw history, clean entities, and business products from day one (ADR-003). Spark is the most widely used open engine for batch lakehouse work.
- **Value:** a reproducible pipeline with six business data products (daily revenue, sales by country, top products, customer revenue, payment success rate, shipment delivery).
- **Limits left:** tables on the local disk, metadata tied to file paths, quality filters that silently dropped rows, manual runs.

### Module 2: Storage Evolution

![Module 2: Storage Evolution: the platform after this module, with its additions in green](diagrams/evolution/m2.svg)

- **Problem:** local files are not how lakehouses run. Compute and storage were coupled.
- **Added:** MinIO, an S3-compatible object store, as the Iceberg warehouse (ADR-007).
- **Value:** the same architecture as a cloud lakehouse: storage outlives compute, and any engine with S3 access can read the tables.
- **Made possible:** adding more engines and services over the same files (DuckDB in Module 5).

### Module 3: Catalog & Metadata Foundation

![Module 3: Catalog & Metadata Foundation: the platform after this module, with its additions in green](diagrams/evolution/m3.svg)

- **Problem:** without a catalog, "which tables exist and which version is current" depends on file paths.
- **Added:** Project Nessie as the Iceberg catalog (ADR-008), and centralized catalog configuration (ADR-009).
- **Why Nessie:** besides tracking tables, it versions the whole catalog like Git: commits, branches, merges. That was the seed of write-audit-publish.
- **Value:** metadata separate from storage, with history.
- **Limits left:** the catalog was in memory (lost on restart), and nothing verified the code automatically.

### Module 3.5: Agent-Ready Baseline

![Module 3.5: Agent-Ready Baseline: the platform after this module, with its additions in green](diagrams/evolution/m3_5.svg)

- **Problem:** the direction changed to an agent-operable platform (ADR-010). Before agents (or humans) change a platform, it must tell them when they broke something.
- **Added:** quarantine tables with rejection reasons instead of silent filters, Nessie persisted in Postgres, an `ops` schema that matches the contract, transformation and contract tests, GitHub Actions CI, and `CLAUDE.md` (ADR-011).
- **Value:** no data disappears without a reason, and every change is checked in seconds. This is the feedback loop the later modules rely on.
- **Made possible:** confident refactoring in every later module.

### Module 4: Asset-Based Orchestration (Dagster)

![Module 4: Asset-Based Orchestration (Dagster): the platform after this module, with its additions in green](diagrams/evolution/m4.svg)

- **Problem:** the pipeline was 18 scripts run in sequence. Nobody could see what depended on what, or which table failed and why.
- **Added:** Dagster with software-defined assets, the pipeline registry (`core/pipeline.py`), table checks on every published table, and Dagster Pipes to run Spark jobs and receive their results (ADR-012). One Dockerfile for all runtime images on Python 3.11.
- **Why Dagster:** it models tables (assets), not tasks, so the graph is the data flow itself. Checks, metadata, and run history attach to each table.
- **Value:** parallel runs, run history, quality status per table, and a blocking check that stops bad data from flowing downstream.
- **Made possible:** one observable, machine-readable model of the platform.

### Module 5: Open Catalog, Write-Audit-Publish, and DuckDB

![Module 5: Open Catalog, Write-Audit-Publish, and DuckDB: the platform after this module, with its additions in green](diagrams/evolution/m5.svg)

- **Problem:** a failed check stopped downstream steps, but the bad table was already visible on `main`.
- **Added:** Nessie's Iceberg REST endpoint (an open protocol any engine speaks), write-audit-publish with one branch per run, the `catalog/main` publish step, and DuckDB as a read-only second engine (ADR-013).
- **Why these tools:** Iceberg REST decouples engines from the catalog's client library. Nessie branches give isolation for free. DuckDB answers queries in milliseconds without a cluster.
- **Value:** readers only see validated data; failed runs keep their branch for diagnosis; any branch can be queried with DuckDB.
- **Made possible:** safe experimentation. Later, agents will work only in their own branches (Module 9).

### Module 6: Data Contracts and Lineage

![Module 6: Data Contracts and Lineage: the platform after this module, with its additions in green](diagrams/evolution/m6.svg)

- **Problem:** the contract was documentation that the code repeated by hand, and it had already drifted (Silver wrote `decimal(13,2)` where the contract said `decimal(12,2)`). Lineage existed only inside Dagster.
- **Added:** contract format 2 with versions, owners, freshness, keys, constraints, and Gold data products; Silver rules generated from the contract; schema checks on Silver and Gold; a CI check for contract versions; OpenLineage events from every job, collected by Marquez (ADR-014, ADR-015). dbt and SQLMesh were evaluated and deferred (ADR-016).
- **Why these tools:** OpenLineage is an open standard, so lineage is not locked into one tool. Marquez is its reference implementation and runs on the existing Postgres.
- **Value:** one specification that the pipeline, Dagster, CI, and agents all read and enforce; schema drift fails the run; breaking contract changes need an explicit version; lineage from raw files to Gold with schemas, versions, owners, and check results.
- **Made possible:** the context an agent needs to explain the platform: what exists, what it should look like, where it came from, and what failed.

### Module 7: Platform MCP Server and Read-Only Agent Operator

![Module 7: Platform MCP Server and Read-Only Agent Operator: the platform after this module, with its additions in green](diagrams/evolution/m7.svg)

- **Problem:** everything an operator needs existed, but behind five APIs and UIs (Dagster, Marquez, Nessie, DuckDB, the contract). Agents had no bounded way in, and nobody knew how well an agent could diagnose a failure.
- **Added:** the NovaLake MCP server with eleven read-only tools; read-only SQL that only accepts one SELECT and cannot touch files or the network; fault-injection scenarios that break a copy of the raw files and run the pipeline without publishing (`novalake_eval`); a harness that scores diagnoses from a rule-based baseline and from Claude Code; job exceptions logged to the Dagster run (ADR-018).
- **Why these tools:** MCP is the protocol agent clients already speak, and its tool annotations carry the permission tier. Running the real pipeline on real branches makes the evaluations honest, and Nessie keeps them away from `main`.
- **Value:** a human or an agent asks "what failed, why, and where did the data come from" in one place. Agent accuracy is a number per failure type, not an impression. A failed job now says why in the run log, also for humans in the UI.
- **Made possible:** giving agents write access in Module 9 only in their own branch, starting from measured diagnoses.

### Module 8: CDC Ingestion

![Module 8: CDC Ingestion: the platform after this module, with its additions in green](diagrams/evolution/m8.svg)

- **Problem:** every run reloaded six CSV snapshots and rebuilt every table. Deletes were invisible, unchanged rows were reread, and nobody could say how far the lakehouse was behind the operational source.
- **Added:** Postgres `ops` as the source of record (seeded from the generator), Debezium reading its write-ahead log into one compacted Kafka topic per table, Bronze jobs that `MERGE` only new events, Silver jobs that recompute only the keys that changed, a `cdc_connector_running` check, a `get_ingestion_status` MCP tool, a change simulator, and a connector-down evaluation scenario (ADR-019).
- **Why these tools:** Debezium reads the WAL, so it captures deletes and adds no load or columns to the source. Kafka keeps the latest event per key forever (compaction), so Bronze can always be rebuilt. Offsets stored on the run's Nessie branch keep write-audit-publish exact: an unpublished run consumes nothing.
- **Value:** the lakehouse follows the operational database, including updates and deletes. Runs read only new events, and Silver recomputes only the affected orders and customers. Lag and connector health are visible in Dagster and to agents.
- **Made possible:** near-real-time products on the same feed (Module 13), and agents that diagnose a stalled feed, not only broken files.

### Module 9: Agent Builder and Operator

![Module 9: Agent Builder and Operator: the platform after this module, with its additions in green](diagrams/evolution/m9.svg)

- **Problem:** agents could explain a failed run, but not act on it. Every fix and every new data product still went through a human's hands, and nothing measured whether an agent's change was right.
- **Added:** agent workspaces (a git worktree per task, on `agent/<id>`, outside the project), the `novalake_write` MCP server in its own `branch-write` tier (`run_tests`, `validate`, `propose`), workspace runs of `novalake_eval` that can never publish, a human CLI to publish a proposal as a pull request, and evaluation suites for code fixes of injected bugs, data products rebuilt from their contract entries (ADR-020), and requests above the agent's level that it must escalate with the `escalate` tool (ADR-021).
- **Why these tools:** git worktrees give each agent a full copy of the code on its own branch with no new infrastructure, and keep it away from the human's checkout and the evaluation answers. A small set of typed write tools, instead of a shell, keeps every side effect visible. Validating with the real pipeline on a Nessie run branch reuses write-audit-publish: the agent's runs cannot reach `main`.
- **Value:** an agent goes from a failed run or a product request to a validated change. `propose` refuses content that no passing run has validated, and the proposal names that run. Hidden tests and scope rules score the change itself, so deleting a check or editing the contract does not pass. The oracle agent proves the harness end to end (3/3 fixes, 3/3 builds, 4/4 escalations).
- **Made possible:** agents that build and operate parts of the platform with humans keeping the merge, and a measurable bar for any agent before it gets more autonomy.

### Module 10: Semantic Layer and BI

![Module 10: Semantic Layer and BI: the platform after this module, with its additions in green](diagrams/evolution/m10.svg)

- **Problem:** each business number lived inside one Gold job. A new question needed a new job, there were no reports for people, and an agent answering "what was revenue in March" wrote its own SQL, so two answers to one question could disagree.
- **Added:** a dimensional model in `novalake.model` (four facts, three dimensions) built by Spark jobs with contract relationships and pinned definitions; Cube serving governed measures with a description, an owner, and a version; a `semantic/reconciliation` asset that compares every measure with its Gold product after each publish; Superset with three reference dashboards on Cube's views, kept in the repository; the MCP tools `list_metrics` and `query_metric`; seven business question evaluations and an escalation scenario that asks to redefine `revenue` (ADR-022).
- **Why these tools:** Cube is an open-source semantic layer that serves one model to BI tools (Postgres protocol) and to code (REST), and reads the lakehouse through DuckDB without a new engine or copy. Superset is the most widely used open-source BI tool and speaks Cube's SQL API. A dimensional model gives measures a granular, stable grain to aggregate, instead of pre-aggregated products. Superset's own metrics, Metabase, Boring Semantic Layer, dbt MetricFlow, and more Gold products were considered (ADR-022).
- **Value:** a business number has one definition. Dashboards and agents read it from `main` only, and the reconciliation proves after every publish that it matches the Gold product the pipeline already checks. Changing what a measure counts is a governed L3 change with a major version, and agents escalate it instead of doing it. The baseline answers 7/7 business questions with governed measures.
- **Made possible:** new business questions answered by combining existing measures and dimensions, and agents that report numbers people can check in a dashboard.

### Module 11: Platform Gateway and Console

![Module 11: Platform Gateway and Console: the platform after this module, with its additions in green](diagrams/evolution/m11.svg)

- **Problem:** agents had one bounded place to ask what failed and why (the MCP server), but people had nine web interfaces on nine ports, and following a failed check meant copying names from Dagster to Marquez to DuckDB.
- **Added:** a Caddy gateway that gives every web interface a name under `novalake.localhost`, and the NovaLake Console: server-rendered pages (Starlette, Jinja2, vendored htmx) whose only access to platform data is the MCP read tier. Home, catalog, a page per data asset, runs, branches, ingestion, measures with a `query_metric` form, and governance, on a design system that draws the lake as depth and pairs every state with a shape and a word. The `new_console_page` change type (L2) (ADR-023).
- **Why these tools:** Caddy routes names to services with a few lines of configuration. Server-rendered Python pages keep the console in the same language, image, and test suite as the platform, and calling the read tools in process means people and agents read the same facts. A dashboard launcher, a shell of iframes, Backstage, OpenMetadata or DataHub, a single-page application, and Streamlit were considered (ADR-023).
- **Value:** no port to remember. A failed check leads to its run, its check in Dagster, its lineage in Marquez, and its rejected rows on the run's branch without typing a name. A measure's value in the console matches its Superset tile to the cent, and anyone can look up who decides a change.
- **Made possible:** pages for what comes next, such as streaming lag and agent proposals, built on the same read tier and design system.
- **Phase 6.1, environments (ADR-024):** `dev`, `uat`, and `main` each pair a git branch (code, a worktree outside the project) with a Nessie branch of the same name (data). Dagster partitions every asset and check by environment, so a run of `dev` executes `dev`'s code, forks from `dev`'s data, and publishes only into `dev`. Each environment reports lineage in its own Marquez namespace, Cube reads any environment through DuckDB 2.0 (one driver and cache per ref), the MCP read tools take the environment, and the console shows the chosen one on every page, with its numbers labelled as previews outside production. CDC tombstones are kept 30 days, and an environment idle longer rebuilds Bronze and Silver. Value: a change can run end to end on real data before it reaches `main`, and production data changes only through production's own runs.
- **Phase 6.2, actions and features (ADR-024):** the console's operate tier. Six confirmed actions (create a feature, run the pipeline, open a promotion pull request, delete a feature, delete a run branch, resume CDC) run as `novalake_ops` runs in a Dagster code location the host serves (`python -m platform_ops.server`), which owns git, worktrees, pushes, and pull requests with the person's own credentials. A features page shows each feature's runs, checks, data diff against `dev`, and promotion state, with agent workspaces as features owned by an agent. Dagster now loads the platform from `main`'s worktree. Value: a person works end to end from one place, every change to the platform is a recorded run, and a promotion opens only for code whose run passed.
- **Phase 6.3, development from the console (ADR-024):** every table, check, and measure links to the files and lines that define it, opened in the person's editor (`vscode://`): in a feature's worktree when a feature is shown, in the project checkout otherwise, with what the operating framework asks to change in the same pull request. The read tool `locate_source` gives agents the same answer. A SQL page runs one read-only `SELECT` on the chosen environment through the `query` read tool. Value: from a failed check to the line that builds it in one click, and a question about the data without leaving the console or writing to it.
- **Phase 6.4, visual pass (ADR-024):** charts where the console showed only numbers: a table's rows at each run and the hours between its publishes against the contract's freshness, run durations, a measure by period, and a run as a timeline of its steps by layer; a one-step lineage graph; runs that update while they run; a command palette (Ctrl+K) and a dark theme. The history comes from read tools first (`get_table_history`), so agents read it too. Charts are server-rendered data with a table view each, in a palette validated for color vision deficiencies. Value: a stale table, a slow run, or a step that failed shows at a glance, and the console reads on a phone.
- **Phase 6.5, framework and documentation (ADR-024):** the item types `environments` (L4), `console_actions` (L4), and `platform_operations` (L2), and the change types `environment_change` and `new_console_action` (L4) in the operating framework; `CLAUDE.md` describes environments, features, and promotion; the module document, this page, and the diagrams show the environments, the `novalake_ops` location, and the actions. Value: who decides a new environment or a new action is written down and enforced by tests, like every other change.
- **Phase 7, the platform wiki (ADR-023 amendment):** the console shows `README.md` and `docs/` as a wiki, read from the chosen environment's tree, with a page tree, a table of contents, search, and Edit and History links; agents read the same pages with `list_docs`, `read_doc`, and `search_docs`. One guide per tool in `docs/tools/` says what it is here, how to reach it, the common tasks, the good practices (each linked to the rule it summarizes), and the problems seen on this platform, with the service's health. Why no wiki engine: the pages are the repository's own files, so they are versioned and promoted with the code, and tests check that every tool has a guide and every reference resolves. Value: people and agents learn how each tool is used here, and its practices, where they work, from documentation that cannot drift from the repository.

### Module 12: Reliable Operations

![Module 12: Reliable Operations: the platform after this module, with the components it extended in green](diagrams/evolution/m12.svg)

- **Problem:** the platform ran only when someone ran it. The home page said "main is up to date" over data 11 days old, the production schedule was stopped, the replication slot kept WAL while `ops` was quiet (375 MB in the spike), and a restore with new Kafka topics lost 64 orders while every check passed. A failed run said which check failed, not why, and nothing showed what a change did to the data.
- **Added:** `get_environment_health`, which judges freshness by the contract; the production schedule on by default and restart policies; a heartbeat the slot can confirm, a 2 GB WAL limit with its check and evaluation scenario, and Bronze's Kafka topic ids; `diagnose_run` and `list_incidents`, which run the evaluations' baseline rules as platform code, with an Incidents page; the `novalake_alerts` sensor; `compare_data` and a Compare page; and backups verified in temporary containers, daily.
- **Why these tools:** none is new. Health and incidents reuse Dagster, the contract, and the evaluations' rules, so the console, the alerts, and agents share one answer; comparison is DuckDB attaching two refs; backups use `pg_dump`, `tar`, and Docker; alerts are a Dagster sensor and an optional webhook. The spike (ADR-025) replaced the planned WAL fix, which did not work, with the heartbeat, and found the silent loss the topic id now prevents.
- **Value:** the data refreshes on its own and says when it is old against its contract. A failure names its cause and what to do, once; a promotion shows what it does to the data; and the data can be recovered from a backup checked to hold the same rows.
- **Made possible:** near-real-time products (Module 13) on a platform that already runs unattended, and an agent asked to fix an incident from the cause the platform gives.

## Capability Growth

| Capability | 1 | 2 | 3 | 3.5 | 4 | 5 | 6 | 7 | 8 | 9 | 10 | 11 | 12 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| End-to-end medallion pipeline | yes | yes | yes | yes | yes | yes | yes | yes | yes | yes | yes | yes | yes |
| Object storage | | yes | yes | yes | yes | yes | yes | yes | yes | yes | yes | yes | yes |
| Dedicated, versioned catalog | | | yes | persistent | persistent | REST | REST | REST | REST | REST | REST | REST | REST |
| Rejected rows kept with reasons | | | | yes | yes | yes | yes | yes | yes | yes | yes | yes | yes |
| Automated tests and CI | | | | yes | yes | yes | yes + contract versions | yes + agent evaluations | yes + feed faults | yes + fix and build evaluations | yes + business questions | yes + business questions | yes + business questions |
| Orchestrated asset graph and run history | | | | | yes | yes | yes | yes + job errors | yes + ingestion metadata | yes + workspace runs | yes + reconciliation | yes + reconciliation | yes + reconciliation |
| Blocking quality checks | | | | | yes | yes | yes + schema | yes + schema | yes + schema | yes + schema | yes + schema | yes + schema | yes + schema |
| Validated publication (WAP) | | | | | | yes | yes | yes | yes + offsets | yes + offsets | yes + offsets | yes + offsets | yes + offsets |
| Second query engine | | | | | | DuckDB | DuckDB | DuckDB | DuckDB | DuckDB | DuckDB | DuckDB | DuckDB |
| Enforced, versioned contract | | | | | | | yes | yes | yes | yes | yes | yes | yes |
| Ownership and freshness | | | | | | | yes | yes | yes | yes | yes | yes | yes |
| Open lineage | | | | | | | yes | yes | yes | yes | yes | yes | yes |
| Agent tools (read tier) | | | | | | | | yes | yes + ingestion | yes + ingestion | yes + governed measures | yes + environments, sources, history | yes + health, diagnosis, comparison |
| Measured agent diagnoses | | | | | | | | yes | yes | yes | yes | yes | yes |
| Change data capture, incremental Bronze and Silver | | | | | | | | | yes | yes | yes | yes | yes |
| Agent tools (branch-write tier), validated proposals | | | | | | | | | | yes | yes | yes | yes |
| Measured agent code fixes and data product builds | | | | | | | | | | yes | yes | yes | yes |
| Dimensional model (facts and dimensions) | | | | | | | | | | | yes | yes | yes |
| Governed measures, reconciled with Gold | | | | | | | | | | | yes | yes | yes |
| Reference BI dashboards | | | | | | | | | | | yes | yes | yes |
| Measured agent answers to business questions | | | | | | | | | | | yes | yes | yes |
| One address for every tool (gateway) | | | | | | | | | | | | yes | yes |
| Console for people over the read tier | | | | | | | | | | | | yes + charts | yes + charts |
| Environments and features, each with its own code and data | | | | | | | | | | | | yes | yes |
| Confirmed actions recorded as runs (operate tier) | | | | | | | | | | | | yes | yes |
| Health judged by the contract, a refresh without a person | | | | | | | | | | | | | yes |
| Incidents with their cause, and alerts | | | | | | | | | | | | | yes |
| Data comparison between environments and moments | | | | | | | | | | | | | yes |
| Verified backups | | | | | | | | | | | | | yes |

## Principles Behind Every Addition

- **A tool joins only for a workload it serves,** recorded in an ADR with the alternatives considered. ADR-016 shows the other side: a tool evaluated and not adopted yet.
- **Open standards over products:** Iceberg, Iceberg REST, S3, OpenLineage. Any component can be replaced without rewriting the data.
- **Previous modules stay stable:** table names, namespaces, and job interfaces do not change without an ADR.
- **Verification before autonomy:** tests, checks, isolation, and observability come before giving agents write access.

## What Comes Next

| Module | Builds on | Adds |
| --- | --- | --- |
| 13. Streaming analytics (optional) | CDC feed (8), agent workspaces and build evaluations (9), semantic layer (10), console (11), reliable operations (12) | Near-real-time Gold products and measures, which agents can build and validate like batch ones, with their lag on the console |
| Candidate: customer and product history | Dimensional model (10), contract (6) | A slowly changing dimension (type 2), so a sale reports the segment its customer had then |
| Later: new products end to end | Branch-write tier (9) | Products new to the platform validated in a workspace: today a workspace run executes only the products the project declares (ADR-020) |

## Keeping This Document Current

Every module, as part of its definition of done:

1. updates "Current Platform" when components or flows change: `docs/diagrams/src/platform.d2`, the table, and the data flow;
2. adds a row to "Evolution at a Glance" and a section to "The Story" with the problem, what was added, why those tools, the value, and what it made possible;
3. adds `docs/diagrams/src/evolution_<module>.d2` (faded: not built yet; green: added by the module) and re-renders the diagrams;
4. updates "Capability Growth" and "What Comes Next".
