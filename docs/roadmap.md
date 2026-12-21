# NovaLake Architecture Roadmap

This roadmap defines how NovaLake evolves module by module from the hardened Module 3 baseline.

Direction: NovaLake becomes an **agent-operable data platform**, a local, open-source lakehouse that AI agents can build and operate safely, with deterministic pipelines and human approval as the controls. The reasons for this direction are recorded in ADR-010 (`docs/decisions.md`).

## Planning Principles

- Deliver one major capability per module while keeping previous modules stable.
- Preserve medallion contracts (`bronze`, `silver`, `gold`) and `novalake.*` identifiers across modules.
- Stay local-first and open source. No managed cloud services are required to run the platform.
- Introduce a new engine or tool only when an ADR justifies the workload it serves.
- Build the agent foundations (verification, safe sandboxes, observability, typed tools) before giving agents write access.
- Keep modules small: each one should fit in roughly 2-4 weeks of part-time work.

## What Agents Need From the Platform

| Need | Platform capability | Module |
| --- | --- | --- |
| Verify their own work | automated tests, CI, quality checks | 3.5, 4 |
| Know what exists | asset graph, machine-readable contracts | 4, 6 |
| Fail safely | Nessie branches with write-audit-publish | 5 |
| Diagnose problems | run history, rejected rows, lineage, job errors in the run log | 3.5, 4, 6, 7 |
| Act through bounded tools | platform MCP server with permission tiers (read tier in 7) | 7, 9 |
| Get human approval | Git pull requests and Nessie branch merges | 9 |
| Answer business questions with governed metrics | semantic layer over a dimensional model | 10 |

## Module Definition of Done

Every module ships with:
- a working local demo (scripted, repeatable)
- at least one ADR for new technology or contract changes
- an updated architecture document and diagram
- an updated `docs/evolution.md`: current architecture, the problem the module solved, why its tools were chosen, and the value they added
- automated tests that run in CI

## Completed Modules

### Module 1 - Lakehouse Foundation

Local Spark + Iceberg, a deterministic synthetic commerce generator, six raw datasets, and a full raw -> bronze -> silver -> gold batch flow.

### Module 2 - Storage Evolution

Iceberg warehouse moved to MinIO object storage via S3A. Compute and storage are decoupled.

### Module 3 - Catalog & Metadata Foundation

Project Nessie is the dedicated Iceberg catalog. The hardening pass centralized Spark catalog configuration in `core/config.py` and strengthened health checks.

Status: completed baseline

## Planned Modules

### Module 3.5 - Agent-Ready Baseline

#### Scope

- align `sql/postgres_init` with the `metadata/datasets.yaml` contract (identifier formats and column names) ahead of CDC
- persist the Nessie version store in the existing PostgreSQL service (JDBC) so catalog state survives restarts consistently with MinIO data
- send rows that fail Silver checks to quarantine tables (with a rejection reason) instead of dropping them silently, and log reject counts
- add transformation and data-quality tests that run on a local Spark session against small fixtures
- add GitHub Actions CI (`pytest`, `ruff`)
- add a `CLAUDE.md` describing repository conventions, commands, and boundaries for coding agents
- clean up stale artifacts (an untitled notebook, `Untitled.ipynb`, Module 1 labels in requirements and metadata)

#### Outcome

The repository can verify itself. Both humans and coding agents get fast, deterministic feedback on every change.

Status: completed (see `docs/architecture/module_03_5_agent_ready_baseline.md` and ADR-011)

### Module 4 - Asset-Based Orchestration (Dagster)

#### Scope

- model each bronze, silver, and gold table as a Dagster software-defined asset
- express Silver/Gold quality rules as Dagster asset checks
- replace the sequential Makefile and script orchestration for pipeline runs
- keep existing job logic reusable from both Dagster and the CLI

#### Why Dagster

An asset graph gives agents a machine-readable model of what exists, what depends on what, and what failed. Run history and asset checks become the first observability surface.

#### Outcome

Pipelines are orchestrated as a dependency graph with run history and quality status per asset.

Status: completed (see `docs/architecture/module_04_asset_orchestration.md` and ADR-012)

### Module 5 - Open Catalog, Write-Audit-Publish, and a Second Engine

#### Scope

- switch Spark from the Nessie-native client to Nessie's Iceberg REST catalog endpoint
- upgrade Iceberg to a current 1.x release
- implement write-audit-publish: each pipeline run writes to a Nessie branch, validates, and merges to `main` only if checks pass
- add DuckDB as a second engine, reading the same Iceberg tables through the REST catalog

#### Engine Roles

- Spark: heavy batch processing, `MERGE INTO`, and later CDC/streaming writes
- DuckDB: interactive queries, fast tests, and the read path for agents (no cluster required)

#### Outcome

NovaLake becomes multi-engine over one open catalog, and every write happens in an isolated branch that can be audited before publication.

Status: completed (see `docs/architecture/module_05_wap_and_duckdb.md` and ADR-013)

### Module 6 - Data Contracts and Lineage

#### Scope

- make `metadata/datasets.yaml` the driver for Bronze ingestion and baseline quality rules
- version contracts and validate schema changes against them in CI
- emit OpenLineage events and visualize them in Marquez
- record ownership and freshness expectations per dataset
- ADR: evaluate a SQL modeling layer (dbt vs SQLMesh) for Gold transformations

#### Outcome

Metadata stops being only documentation and becomes the specification that pipelines and agents rely on.

Status: completed (see `docs/architecture/module_06_contracts_and_lineage.md`, ADR-014, ADR-015, and ADR-016)

### Module 7 - Platform MCP Server and Read-Only Agent Operator

#### Scope

- build a NovaLake MCP server exposing typed tools, for example:
  - `list_datasets`, `describe_dataset` (contracts and schema)
  - `get_lineage`
  - `get_run_status`, `get_asset_checks`
  - `run_quality_check`
  - `query` (read-only, via DuckDB)
- an agent workflow that diagnoses failed runs and explains root causes
- fault-injection scenarios (schema drift, bad records, missing files, broken references) with an evaluation harness that scores agent diagnoses

#### Outcome

Agents can observe and explain the platform through bounded tools. Their usefulness is measured, not assumed.

Status: completed (see `docs/architecture/module_07_mcp_agent_operator.md` and ADR-018)

### Module 8 - CDC Ingestion

#### Scope

- PostgreSQL -> Debezium -> Kafka (KRaft mode) -> incremental Bronze with Iceberg `MERGE INTO`
- incremental Silver processing from Bronze changes
- observability for offsets, lag, and failures exposed through Dagster and the MCP server

#### Outcome

NovaLake moves from batch snapshots to operational-source continuity, with ingestion health visible to humans and agents.

Status: completed (see `docs/architecture/module_08_cdc_ingestion.md` and ADR-019)

### Module 9 - Agent Builder and Operator (Write Access)

#### Scope

- branch-scoped write tools: agents work only in their own Nessie branch and Git branch
- agent-proposed fixes for failed runs: diagnose, patch, validate in a branch, open a pull request
- agent-built data products: from a contract specification to pipeline, tests, and a pull request
- human approval remains required to merge code and publish Nessie branches
- extend the evaluation harness to score proposed fixes and generated products

#### Outcome

Agents build and operate parts of the platform under explicit guardrails. Humans keep final authority.

Status: completed. Phase 1 built agent workspaces, the branch-write tier, and code-fix evaluations. Phase 2 built data product build evaluations: agents rebuild Gold products from their contract entries. See `docs/architecture/module_09_agent_builder.md` and ADR-020.

### Module 10 - Semantic Layer and BI

#### Scope

- a dimensional model (facts and conformed dimensions) in `novalake.model`, built from Silver and governed by the contract
- a semantic layer (Cube): measures defined once, with owners and versions, served over SQL and REST from `main` only
- a visual BI layer (Apache Superset) on the semantic layer: charts and dashboards built by drag and drop, with reference dashboards versioned in the repository
- MCP read tools (`list_metrics`, `query_metric`) so agents answer business questions with the same measures as dashboards
- reconciliation checks between the measures and the Gold products, and new item and change types in the framework

#### Outcome

Business questions are answered from governed measures, by people in dashboards and by agents through tools, without a new job per question.

Status: completed. Phase 0 was the spike, phase 1 the dimensional model, phase 2 Cube and the reconciliation, phase 3 Superset, phase 4 the agent tools and business question evaluations, and phase 5 the framework and documentation. See `docs/architecture/module_10_semantic_layer_bi.md` and ADR-022.

### Module 11 - Platform Gateway and Console

#### Scope

- a gateway (Caddy) that gives every web interface a name under `novalake.localhost` instead of a port
- the NovaLake Console: a read-only web application, built on the MCP server's read tools, with a home page, a catalog with one page per data asset, runs, branches, ingestion, metrics, and governance
- deep links from every console page into the tool that owns the detail (Dagster, Marquez, Superset, MinIO, Nessie)
- a design system of its own, and new item and change types in the framework

#### Outcome

People get one address and one place to answer the questions that span the platform's services, with the same facts agents read through the MCP server.

Status: completed. Phase 0 was the spike, phase 1 the gateway, the design system, and the home page, phase 2 the catalog and data asset pages, phase 3 the runs, branches, and ingestion pages, phase 4 the metrics and governance pages, and phase 5 the framework and documentation. See `docs/architecture/module_11_platform_console.md` and ADR-023.

#### Phase 6 - Environments, Feature Branches, and Actions from the Console

- environments `dev`, `uat`, and `main`, each a git branch (code) paired with a Nessie branch (data), and each owning its data
- feature branches created from an environment, with their own code and data; agent workspaces become features owned by an agent
- promotion of code from `dev` to `uat` to `main` through pull requests; each environment rebuilds and publishes only after its run passed
- a closed set of console actions, confirmed by the person and recorded as Dagster runs; edit links into the person's editor; a read-only SQL page
- a visual pass on the console: charts, a run timeline, a lineage graph, live runs

Outcome: people develop end to end from the console, and a change reaches production data only through its environments.

Status: completed. Phase 6.0 was the spike (ADR-024 accepted), 6.1 the environments, 6.2 the actions and features, 6.3 development from the console, 6.4 the visual pass, and 6.5 the framework and documentation. See `docs/architecture/module_11_phase_6_environments.md` and `docs/architecture/module_11_platform_console.md`.

#### Phase 7 - Platform Wiki in the Console

- a wiki in the console, in the style of the Azure DevOps project wiki: a page tree, rendered pages, a table of contents, search, and edit and history links, read directly from the Markdown files of `docs/` on the chosen environment
- read tools `list_docs`, `read_doc`, and `search_docs`, so agents read the same documentation
- one guide per tool in `docs/tools/` (what it is here, how to reach it, common tasks, good practices, known problems, references), with tests that every component and gateway route has one

Outcome: people and agents find how to use each tool, and its good practices, where they work, from documentation that cannot drift from the repository.

Status: completed. Phase 7.1 added the read tools, 7.2 the wiki pages, 7.3 the tool guides, and 7.4 the framework and documentation. See `docs/architecture/module_11_phase_7_wiki.md` and `docs/tools.md`.

### Module 12 - Reliable Operations

#### Scope

- freshness judged by the contract, through one read tool that the home page, alerts, and agents share
- a production schedule that runs by default and catches up, services that restart with Docker
- a change feed that does not retain WAL without limit
- alerts for production: a failed run, stale data, a stopped feed, an old backup
- incidents that explain themselves: cause, evidence, and recommended action of a failed run, without a model
- data comparison between two branches or two moments, before a promotion
- backups of the catalog and the tables, with a tested restore

#### Outcome

The platform stays trustworthy between runs: it refreshes on its own, says when its data is old, asks for help once, and can be recovered.

Status: completed in two deliveries. Delivery 1 (phases 12.0 to 12.3): ADR-025, environment health, the schedule and restarts, and the change feed. Delivery 2 (12.4 to 12.7): incidents and alerts, data comparison, backups, and documentation. See `docs/architecture/module_12_reliable_operations.md`.

### Candidate After Module 12 - Customer and Product History

`dim_customer` and `dim_product` keep only the current value, so a customer who becomes VIP moves past sales to VIP. History (a slowly changing dimension of type 2) would report each sale with the segment the customer had then. It changes the contract, the model's keys, and the measures (L4, with an ADR). History starts when it is built: the compacted topics do not keep every old version.

### Module 13 - Streaming Analytics (Optional)

#### Scope

- micro-batch or streaming processing for selected KPIs on top of the CDC feed
- near-real-time Gold data products

#### Outcome

The platform supports both batch and low-latency analytical patterns.

## Open Decisions

- Object storage: the MinIO community distribution changed in 2025. Keep the pinned image for now, and evaluate SeaweedFS or Garage only if maintenance becomes a problem.
- Spark 4.x upgrade: deferred until the Iceberg and Nessie integrations used by NovaLake are confirmed stable on it.
- SQL modeling layer: evaluated in Module 6 and deferred (ADR-016). Revisit when Gold grows or agents author data products (Module 9).

## Cross-Module Continuity

- Medallion layering remains the core data contract.
- Object storage remains the physical table storage layer.
- Shared utilities (`core/config.py`, `core/spark.py`) remain the main evolution seam.
- ADRs in `docs/decisions.md` record every architecture decision.
