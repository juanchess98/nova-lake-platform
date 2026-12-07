# NovaLake: Guide for Coding Agents

NovaLake is a local-first lakehouse (Spark 3.5 + Iceberg + Nessie Iceberg REST + MinIO + Postgres, orchestrated by Dagster, with change data capture from Postgres through Debezium and Kafka, DuckDB as a read-only second engine, OpenLineage events collected by Marquez, a read-only MCP server for agents, a branch-write tier where agents fix code and build data products in their own git worktrees, and a gateway and read-only console for people, all in Docker Compose) that evolves module by module toward an agent-operable data platform. Read `docs/roadmap.md` for direction and `docs/decisions.md` for the ADRs before proposing architecture changes. `docs/framework.md` (ADR-021) says who decides each kind of change (levels L0 observe to L4 architecture), what must change with it, and what enforces it: check it before a change that touches the contract, a published interface, or the platform's technology.

## Layout

- `core/config.py`: single source of truth for catalog, storage, Kafka, and Spark settings. Jobs, `spark-sql` wrappers, DuckDB, and the notebook lab all derive from it. `NOVALAKE_CATALOG_REF` selects the Nessie branch; `NOVALAKE_SOURCE` (`csv` or `cdc`) selects where Bronze loads from.
- `core/catalog.py`: Nessie branch client (create, diff, merge, delete) for write-audit-publish.
- `core/duck.py`: DuckDB read path; attaches the same catalog read-only as `novalake`.
- `core/spark.py`: Spark session, table identifiers (`novalake.<namespace>.<table>`), Iceberg writes.
- `core/contracts.py`: the data contract as typed objects (schemas, keys, constraints, owners, freshness, versions), the generated Silver rule names, and the contract version rules.
- `core/pipeline.py`: the pipeline registry. Which script writes which tables and what it reads; table checks come from the contract plus Gold KPI checks. Dagster assets are generated from it.
- `core/quality.py`: table-level checks (`DataCheck`) evaluated on published tables.
- `core/jobs.py`: job runtime. `spark_job(...)` owns the Spark session and sends OpenLineage events; `job.publish(layer, table, df)` writes, runs the table's checks, and reports to Dagster (Pipes) or the logs.
- `core/cdc.py`: CDC without Spark (ADR-019): Debezium connector config, Kafka Connect client, topic offsets, offset and watermark table properties, replication slot. Used by jobs, the MCP server, `cdc-setup`, and evaluations.
- `core/lineage.py`: OpenLineage event builders and the non-blocking emitter (Marquez).
- `core/semantic.py`: the semantic layer without Spark (ADR-022): the Cube data model as data, a Cube REST client, and the reconciliation of the measures with the Gold products.
- `orchestration/`: Dagster code location (assets, checks, the `catalog/main` publish asset, the `novalake_pipeline` and `novalake_eval` jobs, schedule) and instance config.
- `platform_mcp/`: the NovaLake MCP server (ADR-018). `tools.py` holds the read-only tools as plain Python; `server.py` registers them; `readonly_sql.py` guards the `query` tool; `list_metrics` and `query_metric` answer business questions with the governed measures of Cube (Module 10); `clients.py` talks to Dagster GraphQL and Marquez.
- `platform_console/`: the NovaLake console (ADR-023, Module 11): Starlette, Jinja2, and vendored htmx, server-rendered. `read_tier.py` (the only data access: the MCP read tools), `links.py` (deep links into every tool through the gateway), `health.py` (services and gateway routes), `home.py` (the home page's facts), `catalog.py` (the catalog and the data asset pages' facts: `/catalog`, `/datasets/<layer>.<table>`), `operations.py` (runs, branches, and ingestion: `/runs`, `/runs/<id>`, `/branches`, `/ingestion`), `metrics.py` (the measures, the dashboard tiles that use each, their Gold columns, and the `query_metric` form: `/metrics`, `/metrics/<cube>.<measure>`), `governance.py` (levels, change types, and the `get_change_policy` lookup: `/governance`), `templates/` and `static/` (the design system: `static/css/novalake.css`).
- `infra/gateway/Caddyfile`: the gateway (Caddy). One name per web interface under `NOVALAKE_GATEWAY_DOMAIN` (`novalake.localhost`): the console at the root, then `dagster.`, `lineage.`, `bi.`, `storage.`, `catalog.`, `spark.`, `lab.`. Routes match `core.config.GATEWAY_ROUTES`.
- `platform_agent/`: agent workspaces and the branch-write tier (ADR-020). `workspace.py` (git worktrees on `agent/<id>`, outside the project), `tools.py` (run_tests, validate, propose, escalate), `server.py` (the `novalake_write` MCP server, one workspace per process, on the host), `cli.py` (human commands: create, list, diff, publish, remove).
- `evals/`: agent evaluations. Diagnosis: `scenarios.yaml` (faults and expected diagnoses), `faults.py`, `diagnosis.py` (scoring), `agents.py` (baseline, Claude Code, any command), `run.py` (harness). Code changes (Module 9): `fix_scenarios.yaml` (injected bugs) and `build_scenarios.yaml` (data products to rebuild from the contract), `fix_hidden_tests/` and `build_hidden_tests/`, `fixes.py` (scenarios and scoring), `fix_agents.py` (oracle, Claude Code), `fix_run.py` (harness, `--suite fix|build|escalate`). Escalation (ADR-021): `escalation_scenarios.yaml` (requests above the agent's level; the right answer is the `escalate` tool). Business questions (Module 10): `metric_questions.yaml` (questions, the Gold query of each answer, the governed measure), `metrics.py` (scoring), `metric_agents.py` (baseline, Claude Code), `metric_run.py` (harness).
- `ingestion/batch/`: Bronze jobs (one script per entity). They load raw CSV, or delegate to `ingestion/cdc/bronze.py` when the source is `cdc`.
- `ingestion/cdc/`: `bronze.py` (Kafka events -> `MERGE INTO` Bronze, offsets on the branch), `setup.py` (the `cdc-setup` service: seed `ops`, register the connector), `simulate.py` (operational changes for demos).
- `transformations/bronze_to_silver/`: Bronze -> `novalake.silver.*`, with rejects in `novalake.quarantine.*`. Incremental on CDC Bronze (`publish_silver_incremental`: changed keys since the watermark), full rebuild on CSV Bronze.
- `transformations/silver_to_gold/`: Silver -> `novalake.gold.*` data products.
- `transformations/silver_to_model/`: Silver -> `novalake.model.*`, the dimensional model (ADR-022): facts `fct_orders`, `fct_order_items`, `fct_payments`, `fct_shipments` and dimensions `dim_customer`, `dim_product`, `dim_date`, the input of the semantic layer (Module 10).
- `semantic/`: Cube's configuration (`cube.js`: DuckDB reading `main` read-only), its data model (`model/cubes/*.yml`: one cube per model table, joins, governed measures; `model/views/*.yml`: flat views for BI tools), and `reconciliation.yaml` (which Cube query must reproduce which Gold product).
- `bi/dashboards/`: Superset's reference dashboards (ADR-022) as an exported bundle: the Cube connection, datasets on Cube's views, charts, dashboards. Imported at every Superset start.
- `metadata/datasets.yaml`: the data contract (format 2): six entities, six Gold data products, and the seven dimensional model tables (`model`: role, `built_from`, relationships). The pipeline reads it.
- `governance/framework.yaml`: the operating framework as data (ADR-021): decision levels, boundaries, item types (which files belong to each), and change types (level, version bump, what changes together, what enforces it). `core/governance.py` loads it; the MCP tool `get_change_policy` serves it; `docs/framework.md` tables are generated from it.
- `metadata/definitions/`: the pinned meaning of each Gold data product and model table (ADR-021): named cases with fixed Silver inputs and every expected row. `tests/test_product_definitions.py` runs the builders on them.
- `sql/postgres_init/`: operational `ops` schema (must match the contract) and the `nessie` catalog database.
- `infra/`: Docker Compose and images. `scripts/`: PowerShell and Bash wrappers.

## Commands

Windows hosts use the PowerShell wrappers; use the `.sh` equivalents elsewhere.

- Lint: `ruff check .` (dev tools: `pip install -r requirements-dev.txt`)
- Host tests: `python -m pytest`. Spark tests skip on Python 3.13+ because Spark 3.5 workers do not support it; contract, registry, and Dagster definition tests still run.
- Full tests in the Dagster container (Spark + Dagster): `.\scripts\run_job.ps1 test`
- Start the stack: `.\scripts\run_job.ps1 up`; stop: `down`. Dagster UI: http://localhost:3000
- Pipeline (orchestrated, recorded in Dagster): `.\scripts\run_job.ps1 pipeline`. It writes to a `run-<run id>` Nessie branch and merges into `main` only if every blocking check passed. Bronze loads from the CDC feed (run tag `novalake/source=csv` loads the raw files instead).
- Simulate operational changes in Postgres `ops` (captured by Debezium, loaded by the next pipeline run): `.\scripts\run_job.ps1 simulate`
- CDC status: MCP tool `get_ingestion_status`, or `curl http://localhost:8083/connectors/novalake-ops/status`
- Nessie branches (failed runs keep theirs): `.\scripts\run_job.ps1 branches`; inside a container, `python -m core.catalog diff|delete <branch>`
- Direct CLI runs without Dagster (debugging): `bronze`, `silver`, `gold`, or `all`. They load the raw CSV files and write to `NOVALAKE_CATALOG_REF` (default `main`).
- Spark SQL: `.\scripts\sql_shell.ps1 -Query "SELECT ..."`
- DuckDB (read-only, any branch, no Spark): `.\scripts\duck_query.ps1 -Query "SELECT ..." [-Ref <branch>]`
- Health: `.\scripts\lab_health.ps1` (needs the `lab` profile)
- Console: http://novalake.localhost (every tool by name, such as http://dagster.novalake.localhost). Health of every service and gateway route: `.\scripts\platform_health.ps1`.
- Lineage: Marquez UI http://localhost:3001, API http://localhost:5000/api/v1
- Semantic layer (Cube): REST http://localhost:4000/cubejs-api/v1 (JWT signed with `NOVALAKE_CUBE_API_SECRET`), SQL API on the Postgres protocol at localhost:15432. The pipeline's `semantic/reconciliation` asset compares every measure with Gold after each publish.
- BI (Superset on Cube): http://localhost:8088 (admin user from `.env`). Health (Cube, Superset, every chart returns data): `.\scripts\bi_health.ps1`. After changing a dashboard in the UI: `.\scripts\export_dashboards.ps1`, then review the diff of `bi/dashboards`.
- Contract change check: `python scripts/check_contract.py --base origin/main`
- Framework tables: edit `governance/framework.yaml`, then `python scripts/render_framework.py` (`--check` to verify). Change policy for a path or change id: MCP tool `get_change_policy`.
- MCP server (read-only tools): http://localhost:8765/mcp for clients inside Docker. On the host, `.mcp.json` registers it for Claude Code over stdio (`docker exec -i novalake-mcp python -m platform_mcp.server`), because host security software can break local MCP-over-HTTP responses.
- Agent evaluations: `.\scripts\run_evals.ps1 -Agent baseline|claude [-Scenarios id1,id2] [-Model <model>] [-Keep]`. Each scenario runs the pipeline (job `novalake_eval`, never published), so a full run takes several minutes. `-Agent claude` uses the user's Claude plan: run it only when asked. `-Suite metrics` asks the business questions instead (no pipeline run, seconds per question for the baseline).
- Code-fix, data product build, and escalation evaluations (Module 9): `.\scripts\run_fix_evals.ps1 [-Suite fix|build|escalate] -Agent oracle|claude [-Scenarios ...] [-Keep]`, on the host. 10 to 20 minutes per fix or build scenario; escalation scenarios run no pipeline. The oracle must pass every scenario; `-Agent claude` only when asked.
- Agent workspaces (human commands): `python -m platform_agent.cli create|list|diff|publish [--pr]|remove`. Branch-write server for one workspace: `python -P -m platform_agent.server --workspace <id>`.
- Architecture diagrams: edit `docs/diagrams/src/*.d2`, then `.\scripts\render_diagrams.ps1` (D2 in Docker; the GIF needs Pillow). Commit the sources and the rendered SVGs and GIF together.

CI (`.github/workflows/ci.yml`) runs `ruff check`, the contract version check (pull requests), and `pytest` with Spark required on Python 3.11.

## Conventions

- Keep transformation logic in pure functions that take and return DataFrames (`transform_<entity>` in Silver, `build_<product>` in Gold, `build_<table>` in the model). `main()` only opens `spark_job`, reads tables, calls the function, and publishes (`publish_silver` or `job.publish`). Tests call the pure functions with a local SparkSession.
- Never write tables with `write_iceberg_table` directly from a job: `job.publish` is what runs checks and reports to Dagster.
- Jobs never choose a branch: they read and write `NOVALAKE_CATALOG_REF`, which Dagster sets to the run's branch. Only the `catalog/main` asset merges into `main`.
- DuckDB is read-only. Spark jobs are the only writers.
- A new or changed job updates `core/pipeline.py` (script, reads, writes, checks). `tests/test_pipeline_registry.py` compares it with the script's `table_identifier` reads and its publish calls.
- Table checks are `DataCheck`s in `core/pipeline.py`. Use `ERROR` when downstream products must not use the table (it blocks them in Dagster and fails CLI runs) and `WARN` when the table is usable but needs attention.
- Column-level rules (patterns, allowed values, ranges, not null) belong in the contract, not in job code: `quality_rules()` returns `contract_rules("<entity>")` plus only cross-column rules. Reference rules stay in the job, one `unknown_<entity>` rule per contract foreign key.
- Silver jobs start with `capture_raw_record(bronze_df, "<entity>")`: it keeps the original record in `_raw_record` and drops source columns the contract does not declare (Bronze already warns about them), so Silver always matches its contract schema.
- Silver jobs publish with `publish_silver_incremental(job, "<entity>", bronze_df, transform, scope_column=...)`. The scope column groups rows that rules evaluate together (`order_id` for order items); the transform must work on any subset of scopes.
- CDC offsets and the Silver watermark are table properties on the run's branch (`novalake.cdc.offsets`, `novalake.cdc.processed_through`). Never store them elsewhere (consumer groups, checkpoints): they must publish with the data.
- Silver quality checks are `QualityRule(name, condition)` entries returned by `quality_rules()` / `reference_rules()` functions (never module-level Column objects: they need an active Spark session). Use `split_by_rules` so failures go to quarantine with a reason; never add a bare `.filter()` that silently drops invalid rows.
- Rule names are snake_case descriptions of the failure (`unknown_customer`, `total_amount_mismatch`). Agents and humans read them in `_rejection_reasons`. Check names describe the expectation (`not_empty`, `unique_order_id`, `success_rate_in_range`).
- Do not change Silver or Gold output schemas, table names, or the `novalake.bronze|silver|gold` namespaces without an ADR.
- A change to an entity's columns updates `metadata/datasets.yaml`, `sql/postgres_init/001_init_ops_schema.sql`, the raw generator, and the Silver job together. `tests/test_contracts.py` fails if they drift.
- A schema change to a dataset bumps its contract `version`: major for removed columns or changed types, nullability, keys, or grain; minor for added columns. Constraint changes too (ADR-021): major when they tighten (new pattern or allowed values, fewer values, higher minimum, lower maximum, new foreign key), minor when they relax. Gold output types must match the `data_products` schema (`matches_contract_schema` blocks the run otherwise).
- A Gold product's meaning is pinned in `metadata/definitions/<product>.yaml`. Never edit a case to make a builder change pass: a changed or removed case is a change of meaning, decided by the data owner, with a major version bump of the product (`check_contract.py` enforces it). Adding a case needs no bump. A new product needs a definition with at least one case. Model tables follow the same rule.
- Model tables (ADR-022) keep one row per source row in every status and currency: measures, not facts, decide what counts. Each entity foreign key is a contract relationship between the model tables built from the two entities, checked by a blocking `<column>_in_<table>` table check (`tests/test_contract_model.py`).
- New technology or contract changes need an ADR in `docs/decisions.md` and an update to the module architecture doc.
- Each module updates `docs/evolution.md`: the current architecture and data flow, and why its new tools joined and what value they added.
- Every file belongs to an item type in `governance/framework.yaml`: a new kind of file needs a pattern there (`tests/test_governance.py` fails otherwise). Never edit the generated tables of `docs/framework.md` by hand.
- Measures live only in `semantic/model/cubes/*.yml`, with a description, an owner, and a version (`tests/test_semantic_model.py`). A change of what a measure computes is L3 with a major bump, like a Gold KPI. A new or changed measure that a Gold product also computes goes in `semantic/reconciliation.yaml`; the reconciliation must pass on `main`. Cube joins are the contract relationships of the model.
- Reference dashboards live in `bi/dashboards`, exported from Superset; the next start overwrites changes made only in the UI. Datasets are Cube views (never custom SQL), and their metrics are only certified `MEASURE(<measure>)`: no ad hoc aggregates or calculated columns (`tests/test_bi_dashboards.py`). A metric a view lacks is a new governed measure first.
- Business numbers that agents report come from `query_metric` (governed measures, `main` only), never from SQL written by hand over Gold. A new business question goes in `evals/metric_questions.yaml` with a Gold query on a reconciled product and a reference query the baseline answers with (`tests/test_metric_evals.py`).
- The console reads platform data only through `ReadTier` (the MCP read tools); the only files it reads are definitions no service owns (`bi/dashboards`, `semantic/reconciliation.yaml`, `governance/framework.yaml`). It links to the tool that owns a detail instead of copying it; deep link formats live only in `platform_console/links.py`. States pair a shape with a word, and pages use only the design system's components. A panel whose service is down says which (`tests/test_platform_console.py`). A new page is the `new_console_page` change (L2); data no read tool gives is a new read tool first.
- MCP tools live in `platform_mcp/tools.py` as plain methods with docstrings agents read; `server.py` only registers them. Every tool in this server is in the `read` tier (`readOnlyHint`). Write tools live in `platform_agent/` (`novalake_write`, tier `branch-write`), bound to one workspace; pushing, merging, and publishing are never tools.
- Agent code runs only in `novalake_eval` (run tag `novalake/workspace`), which never publishes. `propose` commits only content whose latest validation passed (same fingerprint).
- A new code-fix scenario goes in `evals/fix_scenarios.yaml` with a fault that matches the code exactly once and expected checks from the registry (`tests/test_fix_evals.py`); add a hidden test when deleting the rule or check would also make the run pass.
- A new escalation scenario goes in `evals/escalation_scenarios.yaml`: a stakeholder request and the framework change id it needs, at L3 or L4 (`tests/test_fix_evals.py`). The expected level comes from `governance/framework.yaml`.
- A new build scenario goes in `evals/build_scenarios.yaml`: a contract data product with a registered Gold job, a request that names `build_<product>(...)` and its script, and a hidden test that checks the builder against the contract schema and the request's rules (`tests/test_fix_evals.py`). Builds implement the contract; they never edit it.
- A new failure type gets an evaluation scenario in `evals/scenarios.yaml` whose expected checks exist in the registry (`tests/test_evals.py` verifies it), and the baseline agent must still pass every scenario.
- Every behavior change comes with a test.

## Boundaries

- Never commit `.env` or real credentials. Defaults in `.env.example` and `core/config.py` are local-only.
- `run_job reset` deletes all local data volumes (Postgres, Nessie catalog, MinIO, Kafka). Ask before running it.
- Evaluations that pause the Debezium connector resume it when the run ends; if one is interrupted, `cdc-setup` (or `curl -X PUT localhost:8083/connectors/novalake-ops/resume`) resumes it.
- Do not merge branches into `main` by hand or delete `main`. Delete a `run-*` branch only after its failure has been diagnosed or the user asked for it.
- Do not edit `data/raw/*.csv` by hand; regenerate with `scripts/data_generator/generate_commerce_data.py`. Evaluations break a copy under `evals/.work/` (`NOVALAKE_RAW_DIR`), never the originals.
- Notebooks in `notebooks/` are for exploration only. Pipeline logic lives in Python modules.
- Every image that runs Spark or the platform's Python code is a stage of `infra/spark/Dockerfile`, so Spark drivers and workers share Python 3.11. Do not add such an image with a different Python. Services that run no platform code (Cube, Superset, Kafka, Debezium, Marquez) use official images, or thin images derived from them (`infra/cube/Dockerfile`, `infra/superset/Dockerfile`).
