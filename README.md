# NovaLake Platform

NovaLake is a modular, local-first lakehouse platform that demonstrates how a modern data platform evolves module by module, toward an **agent-operable data platform** that AI agents can build and operate safely under human control (see ADR-010 and `docs/roadmap.md`).

**Current baseline:** Module 12 - Reliable Operations.

## Module 12 Deliverables

Module 12 makes the platform run without a person, and say when it cannot be trusted (ADR-025):

- **Health by the contract:** the read tool `get_environment_health` judges an environment's last publish against the contract's freshness and adds its last run, its schedule, the change feed, and the last backup. The home page, the alerts, and agents read it, so they cannot disagree.
- **A platform that starts on its own:** the production refresh runs by default (`schedule_starts` in `governance/environments.yaml`), long-running services restart with Docker, and `run_job up` starts the host's `novalake_ops` server.
- **A change feed that keeps little WAL:** the Debezium connector sends a heartbeat the replication slot can confirm, Postgres keeps at most 2 GB of WAL for it, and Bronze rebuilds when its Kafka topic is a new one, so a restore cannot skip events.
- **Incidents that explain themselves:** `diagnose_run` gives a failed run's cause, evidence, tables downstream, and what to do, with the rules the evaluations measure; the console's **Incidents** page groups failures until the next publish. The sensor `novalake_alerts` reports each problem of `main` once, to a webhook when `NOVALAKE_ALERT_WEBHOOK_URL` is set.
- **Data comparison:** `compare_data` and the **Compare** page show what a change does to the data, table by table and row by row, and a promotion's confirmation shows the summary.
- **Verified backups:** `run_job backup` dumps Postgres and copies the object store outside the project; `verify-backup` restores it into temporary containers and compares row counts; the daily job `novalake_backup` does both and keeps seven.

Try it:

```powershell
.\scripts\run_job.ps1 backup
.\scripts\run_job.ps1 verify-backup
```

Then open `http://novalake.localhost`: the home page says how old `main` is against its contract, **Incidents** lists what did not publish, and **Compare** shows `main` against `dev`.

Upgrading from Module 11: `run_job up` recreates Postgres with the WAL limit, re-registers the connector with its heartbeat, and starts the `novalake_ops` server. No `reset` is needed. Bronze stores its topic ids on the next run without rebuilding.

## Module 11 Deliverables

Module 11 gives people what the MCP server gives agents: one address for every tool, and one place to follow what spans the platform's services (ADR-023):

- **Gateway (Caddy):** every web interface has a name under `novalake.localhost` instead of a port: `dagster.`, `lineage.`, `bi.`, `storage.`, `catalog.`, `spark.`, and `lab.novalake.localhost`. It listens only on the host loopback (port 80). The direct ports stay for scripts and CLIs.
- **NovaLake Console** (`http://novalake.localhost`): read-only pages whose only access to platform data is the MCP read tier, so people and agents read the same facts.
  - Home: the last pipeline run as layers from the sources to `main`, the checks that need attention, the CDC feed, and every service's health.
  - Catalog: every table the contract promises, and one page per data asset with its contract, checks, data on `main`, rejected rows, and lineage.
  - Runs, branches, and ingestion: a failed run's errors and checks, the branch it kept, its rejected rows on that branch, and the CDC state.
  - Metrics: each governed measure, a form that asks `query_metric`, the dashboard tiles that use it, and the Gold columns it reconciles with.
  - Governance: the decision levels, and the change policy of any path or change type.
- **Links, not copies:** every page links into the tool that owns the detail (Dagster, Marquez, Superset, MinIO, Nessie).
- **Health:** `.\scripts\platform_health.ps1` checks every service and gateway route.

Try it:

```powershell
.\scripts\platform_health.ps1
.\scripts
un_evals.ps1 -Agent baseline -Scenarios invalid_values_payments -Keep
```

Then open `http://novalake.localhost`, go to **Runs**, and follow the evaluation run to its warning, its lineage, and its rejected rows.

Upgrading from Module 10: `run_job up` starts the `console` and `gateway` services and restarts Spark with its reverse proxy. No `reset` is needed. If port 80 is taken, set `NOVALAKE_GATEWAY_PORT` in `.env`.

## Module 10 Deliverables

Module 10 defines each business measure once and serves it to people and agents alike (ADR-022):

- **Dimensional model:** `novalake.model` holds four facts (`fct_orders`, `fct_order_items`, `fct_payments`, `fct_shipments`) and three dimensions (`dim_customer`, `dim_product`, `dim_date`), built from Silver by Spark jobs. They are declared in the contract's `model` section, with relationships checked by blocking `<column>_in_<table>` checks and meanings pinned in `metadata/definitions/`.
- **Semantic layer (Cube):** governed measures in `semantic/model/cubes/*.yml`, each with a description, an owner, and a version, plus flat views for BI tools. Cube reads the model on `main` only, read-only, through DuckDB, and serves it over REST (`http://localhost:4000/cubejs-api/v1`) and the Postgres protocol (`localhost:15432`).
- **Reconciliation:** after every publish, the Dagster asset `semantic/reconciliation` asks Cube for every measure that a Gold product also computes (`semantic/reconciliation.yaml`) and fails if any row differs.
- **BI (Apache Superset):** three reference dashboards (Sales, Products, Operations) on Cube's views at `http://localhost:8088`, kept in `bi/dashboards` and imported at every start. Charts use only `MEASURE(<measure>)`. `.\scripts\bi_health.ps1` checks that every chart returns data; `.\scripts\export_dashboards.ps1` exports changes made in the UI.
- **Agents:** the MCP tools `list_metrics` and `query_metric` answer business questions with the same measures as the dashboards. Seven business question evaluations score the numbers and the measure used, and an escalation scenario asks to redefine `revenue`, which the agent must escalate (L3).

Try it:

```powershell
.\scripts\run_job.ps1 pipeline
.\scripts\bi_health.ps1
.\scripts\run_evals.ps1 -Suite metrics -Agent baseline
```

Upgrading from Module 9: `run_job up` builds the Cube and Superset images and starts them; Superset creates its `superset` database in Postgres on the first start. No `reset` is needed. The next pipeline run builds the model tables and publishes them with the rest.

## Module 9 Deliverables

Module 9 lets agents change the platform under explicit guardrails: fix what they diagnose, and build data products from the contract.

- **Agent workspaces:** a git worktree of the platform per task, on branch `agent/<id>`, outside the project checkout (`../novalake-agent-workspaces`). Dagster and the Spark workers mount them read-only.
- **Branch-write MCP server** (`novalake_write`, tier `branch-write`): bound to one workspace, with `run_tests` (pytest in the platform container), `validate` (the whole pipeline on the workspace's code, job `novalake_eval`, never published), and `propose` (commits the change only if its latest validation passed). No tool pushes, merges, or publishes.
- **Human review:** `python -m platform_agent.cli publish <id> --pr` pushes the branch and opens a pull request from the proposal. Merging stays on GitHub.
- **Code-fix evaluations:** three injected bugs (a Gold KPI, a Gold filter, a Silver rule). The agent must find the bug from the faulty run, fix, validate, and propose. The harness scores validation, the full suite with the original tests and hidden tests, the scope of the change, and the proposal. An oracle agent checks the harness, and Claude Code runs confined to the workspace (file tools only, no shell).
- **Data product build evaluations:** three Gold products removed from the workspace (job and registry entry) with their contract entries kept. The agent builds each one from the contract and a product request, registers its checks, tests, validates, and proposes. Hidden tests check the output against the contract schema and the business rules, and a build that edits the contract is out of scope.

Try it:

```powershell
.\scripts\run_fix_evals.ps1 -Agent oracle -Scenarios inverted_success_rate
.\scripts\run_fix_evals.ps1 -Suite build -Agent oracle -Scenarios rebuild_customer_revenue
```

Upgrading from Module 8: `run_job up` recreates Dagster and the Spark worker with the workspaces mount. No `reset` is needed.

## Module 8 Deliverables

Module 8 makes the operational Postgres the source of record and loads its changes incrementally:

- **Change data capture:** Debezium (Kafka Connect) reads the write-ahead log of the `ops` schema into Kafka (KRaft mode), one compacted topic per table (`novalake.ops.<entity>`). `cdc-setup` seeds `ops` from `data/raw` on the first start and registers the connector.
- **Incremental Bronze:** each Bronze job reads only the events since its last offsets and `MERGE`s them by key; deletes stay as marked rows (`_cdc_deleted`). Offsets are stored on the run's Nessie branch, so they reach `main` only when the run publishes.
- **Incremental Silver:** Silver recomputes only the keys whose rows, or parent rows, changed since its watermark (a customer who moves revalidates their orders), in Silver and quarantine.
- **Ingestion health:** a `cdc_connector_running` check on every Bronze table, offsets, lag, and events per operation in Dagster, and a twelfth MCP tool, `get_ingestion_status`, with connector state, replication slot, lag per table, and Silver watermarks.
- **Schema drift:** each CDC row records the columns the source sent (`_cdc_columns`), so a column added to or dropped from `ops` is reported by the same Bronze checks as for CSV files.
- **Feed faults for agents:** `cdc_connector_paused` pauses the connector during a run, and the agent must diagnose `cdc_connector_down`. `cdc_new_column_products` adds a column to `ops.products`, and the agent must find the unexpected column.

Try it:

```powershell
.\scripts\run_job.ps1 simulate
.\scripts\run_job.ps1 pipeline
```

Upgrading from Module 7: `run_job up` rebuilds the images (Spark's Kafka source), restarts Postgres with logical replication, starts Kafka, Kafka Connect, and `cdc-setup`, and seeds `ops`. No `reset` is needed. The first pipeline run rebuilds Bronze and Silver from the Kafka snapshot; Gold is unchanged.

## Module 7 Deliverables

Module 7 gives agents typed, read-only access to the platform and measures how well they diagnose failures:

- **NovaLake MCP server** (`http://localhost:8765/mcp`): read-only tools (eleven in Module 7, `get_ingestion_status` in Module 8, `get_change_policy` with ADR-021, `list_metrics` and `query_metric` in Module 10: fifteen) over the contract and registry, Dagster runs and checks, Marquez lineage, Nessie branches, quarantine, raw source files, DuckDB, and the governed measures of the semantic layer (Cube). Every tool is in the `read` permission tier. `.mcp.json` registers it for Claude Code in this repository over stdio (`docker exec` into the `mcp` container).
- **Read-only SQL for agents:** the `query` tool runs one SELECT on any branch with DuckDB, with no access to local files or the network, a row cap, and a timeout.
- **Fault-injection evaluations:** six scenarios (missing column, unexpected column, missing file, empty file, invalid values, broken references) break a copy of the raw files, run the pipeline on a branch without publishing (`novalake_eval`), and score the agent's diagnosis. Agents: a rule-based baseline and Claude Code (headless, limited to the MCP tools).
- **Job errors in the run log:** a failed job now logs its exception to Dagster, so the cause is visible in the UI and to agents, not only in the process output.

Run the evaluations:

```powershell
.\scripts\run_evals.ps1 -Agent baseline
.\scripts\run_evals.ps1 -Agent claude -Scenarios missing_column_orders
```

Upgrading from Module 6: `run_job up` rebuilds the images (adds the MCP SDK) and starts the `mcp` service. No `reset` is needed.

## Module 6 Deliverables

Module 6 makes the data contract the specification the pipeline runs on, and records lineage in an open format:

- **Contract-driven pipeline:** `metadata/datasets.yaml` (format 2) declares, per dataset, its version, owner, freshness, keys, and column constraints, and the Gold data products with their grain and schema. Bronze reads source files from it, Silver generates its baseline record rules from it (`invalid_<col>`, `missing_<col>`, ...), and every Silver and Gold table is checked against its contract schema.
- **Contract versioning in CI:** `scripts/check_contract.py` rejects pull requests that change a table schema without the right version bump (major for breaking, minor for added columns).
- **Owners and freshness in Dagster:** assets carry the contract owner, a freshness policy (warn after 26 h, fail after 50 h), the contract version, and the column schema.
- **OpenLineage and Marquez:** every job reports what it read and wrote, with schemas, row counts, Iceberg snapshots, check results, and its Nessie branch. Marquez (`http://localhost:3001`) shows lineage from the raw CSV files to Gold.
- **A drift found and fixed:** Silver wrote money columns as `decimal(13,2)` while the contract said `decimal(12,2)`. The new schema check caught it, and Silver now matches the contract (values unchanged).

Upgrading from Module 5: no `reset` is needed. `run_job up` rebuilds the images, starts Marquez, and creates its database.

## Module 5 Deliverables

Module 5 makes publication safe and opens the catalog to a second engine:

- **Write-audit-publish:** each orchestrated run writes every table to its own Nessie branch (`run-<run id>`) and checks the tables there. A `catalog/main` asset merges the branch into `main` only when every blocking check passed. A failed run leaves `main` untouched and keeps its branch for diagnosis (`run_job branches`).
- **Open catalog:** Spark uses Nessie's Iceberg REST endpoint instead of the Nessie client. Nessie holds the warehouse and MinIO endpoint, and engines need only the catalog URI and their storage credentials.
- **DuckDB as a second engine:** `duck_query` reads the same tables (`novalake.gold.daily_revenue`) read-only, on `main` or any branch, without a Spark cluster.
- **Current versions:** Spark 3.5.10, Iceberg 1.12.0, Nessie 0.110.1, DuckDB 2.0.1.

Upgrading from Module 4: no `reset` is needed. `run_job up` rebuilds the images, and Nessie serves the existing tables over Iceberg REST.

## Module 4 Deliverables

Module 4 turns the pipeline into an asset graph that humans and agents can inspect:

- **Dagster assets:** every Bronze, Silver, quarantine, and Gold table is a software-defined asset, with the raw CSV files as source assets. The Dagster UI (`http://localhost:3000`) shows lineage from raw files to Gold, run history, and per-table metadata (row count, Iceberg snapshot id, rejection reasons).
- **Asset checks:** each table has checks that run on the published table: not empty, unique primary key or grain, contract columns present in Bronze, KPI ranges in Gold. ERROR checks block downstream assets; WARN checks (rejected Silver records) flag the table.
- **One registry:** `core/pipeline.py` declares which script writes which tables, what it reads, and its checks. Dagster definitions are generated from it, and a test compares it with the scripts.
- **Unchanged jobs:** assets run the same job scripts with `spark-submit` through Dagster Pipes, so `run_job bronze|silver|gold|all` still works without Dagster.
- **One Python everywhere:** all runtime images (Spark, Dagster, notebook lab) are built from one Dockerfile on Java 17 and Python 3.11.

Upgrading from Module 3.5: no `reset` is needed. `run_job up` rebuilds the images, and Dagster creates its `dagster` database on first start.

## Module 3.5 Deliverables

Module 3.5 makes the repository able to verify itself, so humans and coding agents get fast, deterministic feedback:

- **Quarantine instead of silent drops:** Silver jobs evaluate named quality rules. Rejected records go to `novalake.quarantine.<entity>` with `_rejection_reasons`, the original Bronze record (`_raw_record`), and `_rejected_at`. Each job logs valid/rejected counts per reason.
- **Persistent catalog:** Nessie stores its version store in Postgres (`JDBC2`, database `nessie`), so catalog state survives restarts like the MinIO data does.
- **Contract-aligned operational schema:** `sql/postgres_init/001_init_ops_schema.sql` now matches `metadata/datasets.yaml` (all six entities) ahead of CDC.
- **Tests that check behavior:** transformation tests for every Silver entity and three Gold products, plus contract tests that compare raw CSV headers and the Postgres schema against `datasets.yaml`.
- **CI:** GitHub Actions runs `ruff check` and `pytest` (with Spark) on every push and pull request.
- **`CLAUDE.md`:** conventions, commands, and boundaries for coding agents.

Upgrading from Module 3: the Postgres init scripts changed and Nessie now needs the `nessie` database, so recreate the local volumes once with `reset` (see Step 6). This deletes local tables; rerun `bronze`, `silver`, and `gold` afterwards.

## Module 3 Deliverables

Module 3 keeps the Module 2 lakehouse flow intact while introducing a dedicated metadata layer with Project Nessie:
- synthetic commerce data generator (`scripts/data_generator/generate_commerce_data.py`)
- six raw datasets (`customers`, `products`, `orders`, `order_items`, `payments`, `shipments`)
- raw -> bronze -> silver -> gold batch pipeline on Spark + Iceberg
- Iceberg warehouse rooted in MinIO via S3A
- Project Nessie catalog service for Iceberg metadata
- separation of compute (Spark), storage (MinIO), and catalog (Nessie)
- six gold analytical data products:
  - `daily_revenue`
  - `sales_by_country`
  - `top_products`
  - `customer_revenue`
  - `payment_success_rate`
  - `shipment_delivery_summary`

MinIO and Nessie are now part of the local platform runtime. Kafka, Debezium, and dbt remain out of scope.

## Module 3 Hardening Pass

This pass does not redesign Module 3. It strengthens the existing baseline so the next modules start from a cleaner operating model:

- shared Spark runtime configuration now reflects Nessie as the real catalog backend
- the notebook lab now derives Iceberg + Nessie + S3A settings from the same shared Python config used by Spark jobs and SQL helpers
- `spark.sql.catalogImplementation=in-memory` is kept only for `spark-sql` wrapper sessions, where it suppresses the embedded Hive metastore and avoids local Derby lock contention
- lab health validation now checks Nessie reachability, Spark catalog visibility, and a representative Gold query
- Nessie local runtime was documented as development-oriented and in-memory (superseded in Module 3.5 by the Postgres-backed version store)

## Architecture Story

NovaLake follows a medallion contract: raw -> bronze -> silver -> gold.

- Raw: reproducible CSV operational data
- Bronze: ingestion-aligned Iceberg tables with technical lineage metadata
- Silver: standardized and validated domain-conformed datasets
- Quarantine: Silver-stage rejects with rule names and the original record (`novalake.quarantine.*`)
- Gold: business-facing analytical data products
- Model: facts and dimensions for the semantic layer (`novalake.model.*`)
- Semantic layer: Cube serves governed measures over the model on `main` to Superset and agents
- Storage: MinIO object storage for Iceberg table data and metadata
- Metadata: Nessie catalog service for Iceberg namespace and table metadata

Module 2 behavior that remains unchanged:

- Bronze, Silver, and Gold jobs keep the same medallion responsibilities
- MinIO remains the physical Iceberg storage layer
- table identifiers stay under `novalake.bronze`, `novalake.silver`, and `novalake.gold`

## Documentation Map

The console shows this documentation as a wiki, on the environment you choose: http://novalake.localhost/wiki. Agents read it with the MCP tools `list_docs`, `read_doc`, and `search_docs`.

- Tool guides (what each tool is here, how to reach it, common tasks, good practices, known problems): `docs/tools.md`
- Platform evolution (current architecture, why each tool joined, and the value it added): `docs/evolution.md`
- Architecture index: `docs/architecture.md`
- Module 1 formal architecture: `docs/architecture/module_01_lakehouse_foundation.md`
- Module 2 formal architecture: `docs/architecture/module_02_storage_evolution.md`
- Module 3 formal architecture: `docs/architecture/module_03_catalog_metadata_foundation.md`
- Module 3.5 formal architecture: `docs/architecture/module_03_5_agent_ready_baseline.md`
- Module 4 formal architecture: `docs/architecture/module_04_asset_orchestration.md`
- Module 5 formal architecture: `docs/architecture/module_05_wap_and_duckdb.md`
- Module 6 formal architecture: `docs/architecture/module_06_contracts_and_lineage.md`
- Module 7 formal architecture: `docs/architecture/module_07_mcp_agent_operator.md`
- Module 8 formal architecture: `docs/architecture/module_08_cdc_ingestion.md`
- Module 9 formal architecture: `docs/architecture/module_09_agent_builder.md`
- Module 10 formal architecture: `docs/architecture/module_10_semantic_layer_bi.md`
- Module 11 formal architecture: `docs/architecture/module_11_platform_console.md`
- Module 11 phase 6 plan (environments, feature branches, and console actions, ADR-024 accepted): `docs/architecture/module_11_phase_6_environments.md`
- Module 11 phase 7 plan (the platform wiki and the tool guides): `docs/architecture/module_11_phase_7_wiki.md`
- Module 12 formal architecture (reliable operations: health, schedule, change feed, incidents, alerts, comparison, backups, ADR-025): `docs/architecture/module_12_reliable_operations.md`
- Data contract model and versioning rules: `core/contracts.py`
- Pipeline registry (tables, dependencies, checks): `core/pipeline.py`
- Agent and contributor guide: `CLAUDE.md`
- Use case: `docs/use_case.md`
- Domain model: `docs/domain_model.md`
- Requirements: `docs/requirements.md`
- Roadmap: `docs/roadmap.md`
- Architectural decisions (ADRs): `docs/decisions.md`
- Operating framework for changes and decisions (ADR-021): `docs/framework.md`
- Stabilization notes: `docs/stabilization.md`
- Metadata contract: `metadata/datasets.yaml`
- Architecture diagrams (D2, ADR-017): `docs/diagrams/platform.svg`, `docs/diagrams/evolution/`, and `docs/diagrams/evolution.gif`, from the sources in `docs/diagrams/src/`
- Historical diagrams (Modules 1 and 2): `docs/diagrams/module-1.png`, `docs/diagrams/module-2 Storage Evolution.png`

## Platform Initialization Guide

This is the recommended local initialization flow for Module 3. It is written to keep startup deterministic, observable, and easy to repeat.

The PowerShell helper scripts are the recommended entrypoint on Windows.

### Step 0. Confirm local prerequisites

Before starting the stack, make sure:

- Docker Desktop or Docker Engine with Docker Compose v2 is installed and running
- the following ports are free on your machine:
  - `5432` for PostgreSQL
  - `7077`, `8080`, `8081` for Spark
  - `8888` for JupyterLab
  - `19120` for Nessie
  - `9000`, `9001` for MinIO API and console
- you are in the project root
- you are on the expected branch for Module 3 work

Best practice:
- treat the local stack as an environment, not just a command sequence
- confirm Docker is healthy before starting jobs
- avoid editing credentials directly in scripts; keep them in `.env`

### Step 1. Create the environment file

NovaLake requires a project-root `.env` file before running any `run_*`, `sql_shell`, or `lab_health` script.

PowerShell:
```powershell
Copy-Item .env.example .env
```

Bash:
```bash
cp .env.example .env
```

Then review the values in `.env`:

- PostgreSQL credentials
- `NOVALAKE_CATALOG_BACKEND=nessie`
- Nessie URI / ref / auth mode
- `NOVALAKE_STORAGE_BACKEND=s3_compatible`
- MinIO access key / secret key
- Iceberg warehouse bucket and prefix

DataOps note:
- do not commit `.env`
- if `.env` already exists from an earlier setup, merge in the new Nessie and MinIO variables from `.env.example` rather than replacing blindly

### Step 2. Build and start the platform services

This starts PostgreSQL, Spark, MinIO, Nessie, Dagster (webserver and daemon), Marquez, Kafka and Debezium, Cube, Superset, and the NovaLake MCP server. The startup command also builds the runtime images (Spark with Iceberg, Nessie, and S3A dependencies, and Dagster on top of it).

PowerShell:
```powershell
.\scripts\run_job.ps1 up
```

Bash:
```bash
./scripts/run_job.sh up
```

Service endpoints after startup:

- NovaLake console: `http://novalake.localhost` (the home of the platform: service health, the last pipeline run, the catalog and a page per data asset, runs, branches, ingestion, measures, governance, search, and every tool by name through the gateway: `dagster.`, `lineage.`, `bi.`, `storage.`, `catalog.`, `spark.`, and `lab.novalake.localhost`). `.\scripts\platform_health.ps1` checks every service and route. The direct ports below stay for scripts and CLIs.
- Dagster UI: `http://localhost:3000`
- Marquez lineage UI: `http://localhost:3001` (API: `http://localhost:5000/api/v1`)
- NovaLake MCP server (read-only tools for agents): `http://localhost:8765/mcp`
- Superset dashboards: `http://localhost:8088` (admin user and password from `.env`)
- Cube REST API: `http://localhost:4000/cubejs-api/v1` (JWT signed with `NOVALAKE_CUBE_API_SECRET`); SQL API (Postgres protocol): `localhost:15432`
- Kafka Connect REST API (Debezium connector status): `http://localhost:8083/connectors/novalake-ops/status`
- Spark master UI: `http://localhost:8080`
- Spark worker UI: `http://localhost:8081`
- Nessie Iceberg REST catalog: `http://localhost:19120/iceberg` (Nessie API: `http://localhost:19120/api/v2`)
- MinIO API: `http://localhost:9000`
- MinIO console: `http://localhost:9001`

Local-development note:
- Nessie persists its version store in the `nessie` Postgres database, so catalog state survives `down`/`up` together with the MinIO data
- Nessie waits for Postgres to be healthy before starting

Optional direct status check:

```powershell
docker compose --env-file .env -f infra/docker-compose.yml ps
```

```bash
docker compose --env-file .env -f infra/docker-compose.yml ps
```

Best practice:
- always wait for services to settle before running Spark jobs
- confirm Nessie and MinIO are reachable before expecting Iceberg tables to be written
- on Windows, prefer the PowerShell wrappers over raw `docker compose` commands for repeatable local operations

### Step 3. Run the medallion pipeline

Run the whole pipeline as a Dagster job. Assets run in dependency order (independent assets in parallel) on a Nessie branch for the run, every table is checked after it is written, and the branch is merged into `main` only if every blocking check passed:

PowerShell:
```powershell
.\scripts\run_job.ps1 pipeline
```

Bash:
```bash
./scripts/run_job.sh pipeline
```

You can also open `http://localhost:3000`, go to **Jobs > novalake_pipeline**, and click **Materialize all**, or materialize a single asset and its upstream dependencies from the asset graph (include `catalog/main` to publish the result). The `novalake_daily_refresh` schedule (06:00 daily) is off by default; turn it on in the UI.

A run that fails a blocking check keeps its branch. List branches, then inspect or delete one:

PowerShell:
```powershell
.\scripts\run_job.ps1 branches
.\scripts\duck_query.ps1 -Ref run-1a2b3c4d -Query "SELECT count(*) FROM novalake.silver.customers"
docker compose --env-file .env -f infra/docker-compose.yml exec spark-master python -m core.catalog delete run-1a2b3c4d
```

Bash:
```bash
./scripts/run_job.sh branches
./scripts/duck_query.sh --ref run-1a2b3c4d "SELECT count(*) FROM novalake.silver.customers"
docker compose --env-file .env -f infra/docker-compose.yml exec spark-master python -m core.catalog delete run-1a2b3c4d
```

Direct CLI runs without Dagster are still available for debugging a single layer. They run the same scripts, write directly to `NOVALAKE_CATALOG_REF` (default `main`), and fail when an ERROR check fails:

PowerShell:
```powershell
.\scripts\run_job.ps1 bronze
.\scripts\run_job.ps1 silver
.\scripts\run_job.ps1 gold
```

Bash:
```bash
./scripts/run_job.sh bronze
./scripts/run_job.sh silver
./scripts/run_job.sh gold
```

`all` runs the three layers in sequence.

### Step 4. Validate the platform state

First, confirm the Nessie catalog endpoint is reachable:

PowerShell:
```powershell
Invoke-WebRequest http://localhost:19120/iceberg/main/v1/config -UseBasicParsing
```

Bash:
```bash
curl http://localhost:19120/iceberg/main/v1/config
```

Then confirm the catalog is visible:

PowerShell:
```powershell
.\scripts\sql_shell.ps1 -Query "SHOW NAMESPACES IN novalake"
```

Bash:
```bash
./scripts/sql_shell.sh -q "SHOW NAMESPACES IN novalake"
```

Then validate that Spark can resolve a representative Gold table through Nessie:

PowerShell:
```powershell
.\scripts\sql_shell.ps1 -Query "SELECT * FROM novalake.gold.daily_revenue ORDER BY order_date"
```

Bash:
```bash
./scripts/sql_shell.sh -q "SELECT * FROM novalake.gold.daily_revenue ORDER BY order_date"
```

Or query it with DuckDB, read-only and without a Spark application:

PowerShell:
```powershell
.\scripts\duck_query.ps1 -Query "SELECT * FROM novalake.gold.daily_revenue ORDER BY order_date DESC LIMIT 5"
```

Bash:
```bash
./scripts/duck_query.sh "SELECT * FROM novalake.gold.daily_revenue ORDER BY order_date DESC LIMIT 5"
```

Operational note:
- the SQL wrapper injects `spark.sql.catalogImplementation=in-memory` only for `spark-sql` sessions, to keep the CLI from opening the embedded Hive metastore while Nessie remains the authoritative Iceberg catalog

Finally, inspect MinIO:

- open `http://localhost:9001`
- sign in with `NOVALAKE_S3_ACCESS_KEY` and `NOVALAKE_S3_SECRET_KEY` from `.env`
- verify bucket `novalake-lakehouse` exists
- verify the `warehouse` prefix contains Iceberg-managed table data for `bronze`, `silver`, and `gold`

Review what Silver rejected and why:

PowerShell:
```powershell
.\scripts\sql_shell.ps1 -Query "SELECT reason, count(*) AS n FROM (SELECT explode(_rejection_reasons) AS reason FROM novalake.quarantine.orders) GROUP BY reason ORDER BY n DESC"
```

Bash:
```bash
./scripts/sql_shell.sh -q "SELECT reason, count(*) AS n FROM (SELECT explode(_rejection_reasons) AS reason FROM novalake.quarantine.orders) GROUP BY reason ORDER BY n DESC"
```

Review asset checks in the Dagster UI (**Assets**, then a table's **Checks** tab), or in the job logs. Each asset also shows its owner, freshness, and column schema from the contract.

Explore lineage in Marquez at `http://localhost:3001`: pick the `novalake` namespace and open a dataset such as `gold.daily_revenue` to see the graph back to the raw CSV files. Each dataset lists its schema, check results (`dataQualityAssertions`), owner, Iceberg snapshot, and Nessie branch.

Before changing `metadata/datasets.yaml`, check whether the change needs a version bump (CI runs the same check on pull requests):

```bash
python scripts/check_contract.py --base origin/main
```

Run the test suite inside the Dagster container, which has Spark and Dagster (the host may lack a Spark-compatible Python):

PowerShell:
```powershell
.\scripts\run_job.ps1 test
```

Bash:
```bash
./scripts/run_job.sh test
```

Best practice:
- validate the catalog endpoint, the catalog view, and the physical storage view
- check storage after the first successful run to confirm compute and storage are correctly separated

### Step 5. Start the optional notebook lab

PowerShell:
```powershell
.\scripts\run_lab.ps1 up
```

Bash:
```bash
./scripts/run_lab.sh up
```

Then open `http://localhost:8888` and use kernel **PySpark (NovaLake)**.

Optional health check for the lab profile:

PowerShell:
```powershell
.\scripts\lab_health.ps1
```

Bash:
```bash
./scripts/lab_health.sh
```

What a healthy result looks like:
- notebook-lab is running
- `http://localhost:8888` responds successfully
- notebook-lab can reach `spark-master:7077`
- `http://localhost:19120/iceberg/main/v1/config` responds successfully
- Spark SQL returns the `bronze`, `silver`, and `gold` namespaces
- Spark SQL returns rows from `novalake.gold.daily_revenue`
- the script ends with `Health check passed.`

### Step 6. Stop the platform cleanly

When you are done, stop the services to avoid leaving containers and ports running in the background.

PowerShell:
```powershell
.\scripts\run_job.ps1 down
```

Bash:
```bash
./scripts/run_job.sh down
```

Best practice:
- shut the stack down cleanly between major config changes
- rebuild after dependency or Dockerfile changes to keep environments reproducible
- treat `down` as part of the operational workflow, not just cleanup, because it confirms containers and the network can be removed cleanly

To start from an empty platform (required once when upgrading from Module 3), remove the data volumes too. This deletes the Postgres `ops` schema, the Nessie catalog, and all Iceberg data in MinIO:

PowerShell:
```powershell
.\scripts\run_job.ps1 reset
```

Bash:
```bash
./scripts/run_job.sh reset
```

### Quick start summary

If you want the shortest safe sequence:

1. Copy `.env.example` to `.env`
2. Run `.\scripts\run_job.ps1 up` or `./scripts/run_job.sh up`
3. Run `pipeline` and follow it at `http://localhost:3000`
4. Validate Nessie at `http://localhost:19120/iceberg/main/v1/config`
5. Run `SHOW NAMESPACES IN novalake`
6. Run `SELECT * FROM novalake.gold.daily_revenue ORDER BY order_date` (Spark SQL or `duck_query`)
7. Check MinIO at `http://localhost:9001`
8. Open the dashboards at `http://localhost:8088`
9. Open the console at `http://novalake.localhost`: every tool by name, and the last run, the catalog, the measures, and the change policies in one place

## Module Evolution

- Module 1: Lakehouse Foundation
- Module 2: Storage Evolution
- Module 3: Catalog & Metadata Foundation
- Module 3.5: Agent-Ready Baseline (CI, data tests, quarantine tables, persistent catalog)
- Module 4: Asset-Based Orchestration (Dagster assets, asset checks, run history)
- Module 5: Open Catalog, Write-Audit-Publish, and DuckDB as a second engine
- Module 6: Data Contracts and Lineage (contract-driven checks, contract versioning, OpenLineage + Marquez)
- Module 7: Platform MCP Server and Read-Only Agent Operator (read-only MCP tools, fault-injection evaluations)
- Module 8: CDC Ingestion (Debezium, Kafka, incremental Bronze and Silver)
- Module 9: Agent Builder and Operator (branch-write tools, code-fix and data product build evaluations)
- Module 10: Semantic Layer and BI (dimensional model, Cube, Apache Superset, governed measures for agents)
- Module 11: Platform Gateway and Console (one address for every tool, a read-only console over the MCP read tier)
- Module 12: Reliable Operations (health by the contract, a self-starting refresh, incidents, alerts, data comparison, verified backups) (current baseline)
- Module 13: Streaming Analytics (optional)

Details and rationale: `docs/roadmap.md` and ADR-010 in `docs/decisions.md`.
