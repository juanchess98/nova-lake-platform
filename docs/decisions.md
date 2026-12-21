# Architectural Decision Records

This file tracks key architecture decisions for NovaLake Platform.

References:
- architecture index: `docs/architecture.md`
- Module 1 formal architecture: `docs/architecture/module_01_lakehouse_foundation.md`
- stabilization notes: `docs/stabilization.md`

## ADR-001: Adopt Apache Iceberg for Core Lakehouse Tables

- Status: Accepted
- Date: 2026-03-05

### Context

The platform requires a table format that can evolve with schema changes, support reliable upserts/reprocessing patterns, and remain engine-friendly for future modules.

### Decision

Use Apache Iceberg tables for all medallion layers in Module 1.

### Alternatives Considered

- Plain Parquet folders with manual metadata management
- Delta Lake
- Hive tables without modern table-format semantics

### Consequences

- Positive:
  - Schema and partition evolution support
  - ACID semantics for batch rewrites
  - Better long-term fit for modular platform growth
- Negative:
  - Requires explicit Spark Iceberg runtime configuration
  - Adds dependency management overhead in local development

### Follow-up

Evaluate catalog migration path (REST/Nessie/Glue) once multi-environment deployment is introduced.

## ADR-002: Use Local Hadoop Catalog for Module 1

- Status: Accepted
- Date: 2026-03-05

### Context

Module 1 prioritizes reproducibility and low setup friction over distributed catalog features.

### Decision

Use Iceberg Hadoop catalog with local warehouse path (`data/warehouse`).

### Alternatives Considered

- Hive Metastore-backed catalog
- REST catalog service
- Cloud-native catalog integrations

### Consequences

- Positive:
  - Minimal infrastructure footprint
  - Fast onboarding for portfolio reviewers
- Negative:
  - No centralized catalog service semantics
  - Not suitable as-is for team-scale deployments

### Follow-up

Introduce a service-backed catalog in a later module when deployment topology expands.

## ADR-003: Enforce Medallion Layering from Day One

- Status: Accepted
- Date: 2026-03-05

### Context

Early projects often collapse ingestion, cleansing, and business logic into a single layer, making evolution difficult.

### Decision

Use explicit namespaces for `bronze`, `silver`, and `gold` from the first module.

### Alternatives Considered

- Single-layer raw-to-mart pipeline
- Two-layer model (staging + marts)

### Consequences

- Positive:
  - Clear separation of concerns
  - Easier lineage and debugging
  - Cleaner path to contracts, orchestration, and observability
- Negative:
  - Slightly higher upfront structure and naming discipline

### Follow-up

Standardize per-layer quality gates and SLAs in future modules.

## ADR-004: Start with Batch CSV Ingestion for Foundational Module

- Status: Accepted
- Date: 2026-03-05

### Context

The first milestone is platform foundation, not full operational ingestion complexity.

### Decision

Start ingestion from local CSV datasets while including PostgreSQL service as near-term operational source.

### Alternatives Considered

- Direct Postgres incremental ingestion in Module 1
- Kafka/Debezium-first architecture

### Consequences

- Positive:
  - Controlled scope and faster architecture validation
  - Reliable deterministic test data
  - Clear progression path into CDC and streaming
- Negative:
  - Does not yet represent production ingestion latency characteristics

### Follow-up

Add object storage in Module 2. CDC via Debezium was later rescheduled: see ADR-010 and `docs/roadmap.md`.

## ADR-005: Pre-Bundle Iceberg Runtime in Custom Spark Image

- Status: Accepted
- Date: 2026-03-06

### Context

Using `spark-submit --packages ...` at runtime introduces dependency on external Maven availability and creates environment-specific failures.

### Decision

Build a custom Spark image (`infra/spark/Dockerfile`) that includes the Iceberg runtime JAR ahead of time.

### Alternatives Considered

- Runtime package resolution with `--packages`
- Manual per-container JAR provisioning

### Consequences

- Positive:
  - More deterministic local runs
  - Less command complexity for users
  - Lower chance of transient dependency-resolution failures
- Negative:
  - Adds a build step when updating Spark/Iceberg versions

### Follow-up

Add image-tagging strategy per module/environment when CI/CD is introduced.

## ADR-006: Add Notebook UX as Optional Lab Profile

- Status: Accepted
- Date: 2026-03-06

### Context

Developers and reviewers need a faster way to explore data and validate outputs without repeating long CLI commands. At the same time, transformation logic must remain production-like and versioned in Python modules.

### Decision

Add an optional JupyterLab service in Docker Compose under profile `lab`, keeping notebooks in `notebooks/` as exploratory interfaces only.

### Alternatives Considered

- No notebook interface (CLI only)
- Notebook-first pipeline implementation

### Consequences

- Positive:
  - Better DX for ad-hoc analysis and demos
  - Stronger portfolio storytelling
  - Preserves production code discipline in `ingestion/` and `transformations/`
- Negative:
  - Additional image/service to maintain
  - Requires explicit guidance to avoid business logic drift into notebooks

### Follow-up

Introduce notebook quality conventions (naming, output clearing, promotion rules) when notebook count grows.

## ADR-007: Move Iceberg Warehouse Storage to S3-Compatible Object Storage

- Status: Accepted
- Date: 2026-03-14

### Context

The local Hadoop catalog from Module 1 is sufficient for a single-host baseline, but it keeps compute and storage coupled to the project filesystem. Module 2 requires object storage semantics while preserving existing Spark job contracts and medallion naming.

### Decision

Keep the Iceberg Hadoop catalog, but move the warehouse root to MinIO through the S3A filesystem (`s3a://novalake-lakehouse/warehouse`) and externalize the endpoint, credentials, bucket, and path-style access configuration through environment variables.

### Alternatives Considered

- Keep the local filesystem warehouse and only add MinIO for raw files
- Introduce a REST or Hive-backed Iceberg catalog in Module 2
- Use runtime `--packages` resolution instead of pre-bundled S3 dependencies

### Consequences

- Positive:
  - Clear compute/storage separation in local development
  - Storage configuration becomes portable across S3-compatible environments
  - Existing ingestion and transformation entrypoints remain stable
- Negative:
  - Requires additional local infrastructure and S3A dependency management
  - Catalog metadata is still file-backed rather than service-backed

### Follow-up

Adopt a service-backed Iceberg catalog in the next platform module once metadata becomes a dedicated architectural concern.

## ADR-008: Introduce Project Nessie as the Dedicated Iceberg Catalog

- Status: Accepted
- Date: 2026-03-17

### Context

Module 2 separated compute from storage by moving Iceberg data into MinIO, but the catalog remained Hadoop-based and still coupled to the warehouse path. Module 3 requires a dedicated metadata layer without changing existing job contracts or physical storage.

### Decision

Use Project Nessie as the Iceberg catalog backend for NovaLake while keeping MinIO as the object store and Spark as the processing engine.

### Alternatives Considered

- Keep the Hadoop catalog in place
- Introduce Hive Metastore
- Introduce a generic Iceberg REST catalog

### Consequences

- Positive:
  - Catalog metadata is now service-backed and decoupled from storage
  - Existing medallion namespaces and table identifiers stay stable
  - The platform gains a clear metadata-layer evolution seam for future modules
- Negative:
  - Adds a new service to the local stack
  - Requires Nessie runtime dependencies in the Spark image
  - Local Module 3 development intentionally runs Nessie with an in-memory version store, so catalog state is not treated as durable across every container lifecycle scenario

### Follow-up

Use the Nessie-backed metadata layer as the foundation for CDC orchestration, metadata-driven pipelines, and metadata intelligence in later modules.

## ADR-009: Centralize Module 3 Spark Catalog Configuration in Shared Helpers

- Status: Accepted
- Date: 2026-04-13

### Context

Module 3 introduced multiple Spark execution surfaces: batch jobs, `spark-sql` helpers, and the optional notebook lab. The core catalog wiring already lived in `core/config.py`, but the notebook runtime still duplicated Iceberg, Nessie, and S3A configuration in Docker Compose. At the same time, `spark.sql.catalogImplementation=in-memory` was still being applied broadly even though Nessie had become the real catalog backend.

### Decision

Make `core/config.py` the shared source of truth for Module 3 Spark catalog settings. Remove `spark.sql.catalogImplementation=in-memory` from the general Spark runtime config, but keep it in the `spark-sql` wrappers only as a local CLI safeguard against the embedded Hive metastore and Derby lock contention.

### Alternatives Considered

- Keep duplicating catalog settings in Docker Compose and shell wrappers
- Remove `spark.sql.catalogImplementation=in-memory` everywhere, including `spark-sql`
- Move all Spark configuration fully into Compose environment variables

### Consequences

- Positive:
  - Runtime configuration now matches the Module 3 architecture more accurately
  - Notebook, jobs, and helper scripts are less likely to drift apart
  - The reason for the remaining `spark-sql` override is explicit and reviewable
- Negative:
  - Wrapper scripts now depend on the shared Python config helper for startup
  - The local `spark-sql` path still carries a CLI-specific compatibility rule that future modules should revisit if the interactive surface changes

### Follow-up

Reassess the CLI-specific Hive suppression rule if NovaLake later standardizes on a different interactive SQL entrypoint or adds stronger automated environment validation.

## ADR-010: Reorient the Roadmap Toward an Agent-Operable Data Platform

- Status: Accepted
- Date: 2026-11-29

### Context

The original roadmap placed AI at the end (Module 8 - AI Copilot), after CDC, streaming, and metadata work. Since then, AI agents have become practical builders and operators of software and data systems. They are only useful and safe when the platform gives them ways to verify their work, isolated environments to fail in, observable state, typed tools, and human approval gates. NovaLake has the right foundation (Iceberg tables and a Nessie catalog with branches), but it has no CI, no data tests, no orchestrator, no lineage, and rows that fail quality checks are dropped silently.

NovaLake is a portfolio and learning project. It must stay local-first and open source to avoid cloud costs. Multiple engines are acceptable when each one is justified by a workload.

### Decision

Make "agent-operable data platform" the guiding direction, and reorder the roadmap so that agent foundations come before agent features and before the heaviest infrastructure:

1. Module 3.5 - Agent-ready baseline (CI, data tests, quarantine tables, persistent Nessie, contract alignment, `CLAUDE.md`)
2. Module 4 - Asset-based orchestration with Dagster
3. Module 5 - Iceberg REST catalog, write-audit-publish with Nessie branches, and DuckDB as a second engine
4. Module 6 - Data contracts and lineage (OpenLineage + Marquez)
5. Module 7 - Platform MCP server and read-only agent operator, with fault-injection evaluations
6. Module 8 - CDC ingestion (Debezium + Kafka)
7. Module 9 - Agent builder and operator with branch-scoped write access and human approval
8. Module 10 - Streaming analytics (optional)

### Alternatives Considered

- Keep the original order (CDC -> streaming -> metadata -> AI copilot)
- Add an AI chat assistant on top of the current platform without new foundations
- Move to a managed cloud lakehouse with built-in AI features

### Consequences

- Positive:
  - Each module adds a capability agents need (verification, sandboxing, observability, tools) before agents get write access
  - Nessie branching, already in place, becomes the safety mechanism for agent and pipeline writes
  - The multi-engine design (Spark for heavy writes, DuckDB for reads and agents) mirrors commercial lakehouse platforms while staying local
  - A clearer portfolio story with measurable agent evaluations
- Negative:
  - CDC and streaming, common in data engineering job requirements, arrive later
  - Adds Dagster, DuckDB, Marquez, and an MCP server to the local stack over time
  - Agent tooling and evaluation conventions are still changing quickly and may need revisiting

### Follow-up

Write separate ADRs for Dagster adoption (Module 4), the REST catalog and write-audit-publish (Module 5), the SQL modeling layer (Module 6), and MCP tool permission tiers (Module 7).

## ADR-011: Quarantine Silver Rejects and Persist the Nessie Catalog

- Status: Accepted
- Date: 2026-11-29

### Context

Module 3 Silver jobs removed invalid records with `.filter()` chains. Nothing recorded how many rows were dropped or why, so data loss was invisible to operators and impossible for an agent to diagnose. Separately, Nessie ran with an in-memory version store while MinIO kept table data on a persistent volume: restarting Nessie lost the catalog and left orphaned Iceberg files.

### Decision

- Express Silver checks as named rules and write failing records to `novalake.quarantine.<entity>` with all failed rule names, the original Bronze record as JSON, and a rejection timestamp.
- Persist the Nessie version store in Postgres (`JDBC2`) using a dedicated `nessie` database in the existing Postgres service.

### Alternatives Considered

- Only log rejection counts, without keeping the records
- A single shared rejects table for all entities
- A data quality framework (Great Expectations, Soda) in this module
- RocksDB on a Docker volume for the Nessie version store, or a separate Postgres instance

### Consequences

- Positive:
  - Every rejected record is queryable with its reasons, which is the first diagnosis surface for agents (Module 7)
  - Per-entity quarantine tables keep the entity schema, so rejects are easy to compare with valid rows
  - Catalog and data share one lifecycle; no orphaned table files after restarts
  - Reuses the Postgres service instead of adding infrastructure
- Negative:
  - Silver jobs run extra Spark actions to log counts
  - Silver and quarantine are separate commits until write-audit-publish lands (Module 5)
  - Existing local environments must recreate their volumes once (`run_job reset`)

### Follow-up

Revisit the rule format in Module 6, when `metadata/datasets.yaml` starts driving quality rules, and evaluate surfacing quarantine counts as Dagster asset checks in Module 4.

## ADR-012: Asset-Based Orchestration with Dagster and Pipes

- Status: Accepted
- Date: 2026-11-29

### Context

Pipeline runs were 18 sequential `spark-submit` calls in shell scripts. Nothing recorded which tables a run built, which ones depended on each other, or whether a published table could be trusted. Agents (Module 7) need a machine-readable graph, run history, and per-table quality status before they can diagnose anything. ADR-011 left quarantine counts as log lines only.

### Decision

- Orchestrate with Dagster (1.13), modeling every Bronze, Silver, quarantine, and Gold table as a software-defined asset and the raw CSV files as external source assets.
- Keep the job scripts as the unit of execution. Each asset runs its script with `spark-submit` through Dagster Pipes; the job reports materialization metadata (row count, Iceberg snapshot id, rejection reasons) and check results back to Dagster.
- Describe the graph once in `core/pipeline.py` (no Dagster dependency): which script writes which tables, what it reads, and the table checks. The Dagster definitions are generated from it, and a test verifies it against the scripts.
- Table checks (`core/quality.py`) run in the job, on the published table. ERROR checks are blocking asset checks (downstream assets do not run); WARN checks, such as rejected Silver records, only flag the asset.
- Run the Dagster webserver and daemon in Docker Compose, with run history in a `dagster` database in the existing Postgres service.
- Move every runtime image to the official `apache/spark:3.5.1-scala2.12-java17-python3-ubuntu` base with Python 3.11 in `/opt/venv`, built as stages of one Dockerfile (`spark`, `dagster`, `lab`). Current Dagster releases require Python 3.11+, and Spark requires the driver (a Dagster run) and the workers to use the same Python minor version.

### Alternatives Considered

- Apache Airflow: task-centric rather than asset-centric, heavier to run locally, and lineage and data quality need extra plugins
- Prefect: good Python ergonomics, but no first-class asset graph or asset checks
- Keep the shell scripts and add logging: no dependency graph, run history, or check status for agents to read
- Dagster assets that create a SparkSession in-process (no Pipes): ties every job to the orchestrator and loses the CLI path
- Great Expectations or Soda for table checks: deferred; the checks needed now are a few lines each, and Module 6 revisits rule definitions with data contracts
- Keep Python 3.8 and pin an old Dagster: Python 3.8 and 3.10 are past end of life

### Consequences

- Positive:
  - One asset graph with lineage from raw files to Gold, run history, and check status per table, readable by humans and agents
  - A failed ERROR check stops downstream assets instead of propagating bad data
  - Job scripts still run unchanged from the CLI (`run_job bronze|silver|gold|all`), which fails on ERROR checks
  - Independent assets run in parallel (up to 3 Spark applications, 4 cores each)
  - One Python version across Spark workers, Dagster, notebooks, and CI
- Negative:
  - Two more containers and a larger image
  - Every table write is followed by check queries (extra Spark actions)
  - The registry in `core/pipeline.py` must be kept in sync with job scripts (enforced by `tests/test_pipeline_registry.py`)
  - Python 3.11 comes from the deadsnakes PPA because the official Spark 3.5.1 images ship 3.8 or 3.10 (Module 6: replaced by a standalone Python installed with `uv`, after Launchpad outages broke image builds)

### Follow-up

- Module 5: run each pipeline in a Nessie branch and publish only if blocking checks pass (write-audit-publish).
- Module 6: generate more of the registry and checks from `metadata/datasets.yaml`, and emit OpenLineage events.
- Module 7: expose run status and asset checks through the platform MCP server.

## ADR-013: Nessie Iceberg REST, Write-Audit-Publish, and DuckDB

- Status: Accepted
- Date: 2026-11-30

### Context

After Module 4, a blocking check stopped downstream assets, but the failing table had already been written to the catalog that every reader uses. Spark reached Nessie through the Nessie-specific Iceberg client, so no other engine could use the catalog without that client. Agents (Module 7) need a lightweight, read-only way to query tables that does not start a Spark application. Iceberg 1.5.2 and Nessie 0.103.3 were more than a year old.

### Decision

- Upgrade to Spark 3.5.10, Iceberg 1.12.0, and Nessie 0.110.1.
- Spark uses Nessie's Iceberg REST endpoint (`type=rest`, `uri=http://nessie:19120/iceberg/<branch>`) instead of the Nessie client. Nessie holds the warehouse and S3 endpoint configuration and returns it per table; Iceberg uses S3FileIO (`iceberg-aws-bundle`), so the Hadoop S3A jars and settings are gone. Existing tables with `s3a://` locations are read in place, without migration.
- Engines use their own MinIO credentials. Nessie's request signing is disabled and no credentials are vended, because local MinIO has no STS service.
- Write-audit-publish per orchestrated run:
  - every step writes to the run's branch `run-<first 8 characters of the Dagster run id>`, created from `main` on first use;
  - the table checks run against the branch;
  - a `catalog/main` asset depends on every table, so it runs only when all blocking checks passed. It merges the branch into `main`, pinning the `main` hash it read, and deletes the branch.
  - A failed run leaves `main` untouched and keeps its branch for inspection.
- Branch operations use Nessie's REST API v2 through a small standard-library client (`core/catalog.py`).
- Add DuckDB (2.0) as a second engine. It attaches the same REST catalog read-only under the same name (`novalake.<namespace>.<table>`) and can read any branch. Its extensions are installed at image build time.
- Direct CLI runs (`run_job bronze|silver|gold|all`) still write to `NOVALAKE_CATALOG_REF` (default `main`) for debugging.

### Alternatives Considered

- Keep the Nessie client (`NessieCatalog`): works for Spark only, and Nessie recommends Iceberg REST for new clients.
- Write-audit-publish with Iceberg's own WAP (`write.wap.enabled`, staged snapshots per table): no atomic publication across tables, and every job would need cherry-pick logic.
- One branch per table or per step: Gold reads Silver, so all steps of a run must share one consistent view.
- Publish from a Dagster run-status sensor: depends on the daemon, publishes asynchronously, and the publication would not appear as an asset with metadata.
- Trino as the second engine: a server and more memory for the same read path that DuckDB provides in-process.
- Vended credentials through MinIO STS: needs separate MinIO users and policies. Revisit when agents get write access (Module 9).

### Consequences

- Positive:
  - `main` only contains tables from runs that passed every blocking check, which closes the Module 4 gap.
  - A run is published atomically across all its tables, as one Nessie merge.
  - Failed runs keep a branch with the exact data that failed, for diagnosis (`run_job branches`, `python -m core.catalog diff`).
  - Spark and DuckDB share one open catalog protocol, so adding another engine only needs configuration.
  - Agents and humans can query any branch with DuckDB without a Spark cluster.
- Negative:
  - Nessie's Iceberg REST support is still marked experimental upstream.
  - Each orchestrated run adds a few catalog API calls and leaves branches behind when it fails, so failed branches need cleanup.
  - Engines need MinIO credentials, so the catalog does not control storage access.
  - Partial runs from the Dagster UI publish only if `catalog/main` is included in the selection.

### Follow-up

- Module 6: record publication lineage (branch, merge hash) in OpenLineage events.
- Module 7: expose `query` (DuckDB, read-only) and branch inspection as MCP tools.
- Module 9: give agents their own Nessie branches with vended, scoped credentials.

## ADR-014: The Data Contract Drives the Pipeline

- Status: Accepted
- Date: 2026-11-30

### Context

`metadata/datasets.yaml` described the six entities, but the pipeline repeated it by hand. Silver jobs hard-coded allowed values and ID patterns, Gold grains and descriptions lived in `core/pipeline.py`, and nothing checked that the tables matched the contract. They did not: Silver wrote monetary columns as `decimal(13,2)` while the contract said `decimal(12,2)`, because `round()` widens a decimal's precision. Agents (Module 7) need one machine-readable specification they can trust, and contract changes need a review rule before agents can propose them (Module 9).

### Decision

- The contract (format 2) holds, per entity:
  - version, owner, freshness, source file, primary and unique keys, foreign keys;
  - columns with type, nullability, and value constraints: `pattern`, `allowed_values`, `minimum`, `exclusive_minimum`, `maximum`.
- A new `data_products` section declares each Gold product's version, description, grain, and schema. Defaults (owner, freshness) apply when a dataset does not override them.
- `core/contracts.py` parses the contract into typed objects, with no Spark or Dagster dependency, and the pipeline reads them:
  - Bronze reads each entity's `file_path` and checks its columns. `has_contract_columns` is ERROR, and the new `no_unexpected_columns` check is WARN.
  - Silver baseline record rules are generated from column constraints with fixed names: `invalid_<col>`, `missing_<col>`, `negative_<col>`, `non_positive_<col>`, and `<col>_out_of_range`. Jobs keep only cross-column and reference rules. A test requires a reference rule for every contract foreign key.
  - Silver and Gold tables get an ERROR `matches_contract_schema` check (columns and Spark types). Gold uniqueness uses the contract grain.
  - Dagster assets get owners, `FreshnessPolicy.time_window` (warn after 26 h, fail after 50 h for the daily schedule), the contract version, and the column schema.
- Versioning: every entity and data product has a semantic version. `scripts/check_contract.py` runs in CI on pull requests and compares the contract with the base branch:
  - breaking changes (removed column, changed type or nullability, changed key or grain) need a major bump;
  - added columns need at least a minor bump;
  - removing a dataset is rejected.
- Silver now casts monetary columns straight to `decimal(12,2)`, so the tables match the contract. The values are unchanged; Gold sums become `decimal(23,2)` instead of `decimal(24,2)`. This ADR is the approval that change needs.
- The rule `unsupported_currency` is renamed `invalid_currency` to follow the convention.

### Alternatives Considered

- JSON Schema or the Open Data Contract Standard (ODCS) as the file format: richer, but more ceremony than six entities need. The parsed model in `core/contracts.py` could export ODCS later.
- Great Expectations or Soda generated from the contract: another runtime and configuration layer, for rules that are a few lines of Spark each.
- Generate all Silver standardization from the contract (types and casing): standardization is entity-specific (canonical segments, upper- and lower-casing), and generating it would hide logic that reviewers need to see.
- Version the whole contract file instead of each dataset: a change to one entity would force a version bump on every consumer.

### Consequences

- Positive:
  - One specification for schemas, keys, constraints, owners, and freshness, read by the pipeline, Dagster, CI, and agents.
  - Schema drift between code and contract fails the run (`matches_contract_schema`) instead of reaching Gold silently.
  - Contract changes that break consumers cannot merge without an explicit major version.
  - New sources with extra columns are flagged (WARN) instead of ignored.
- Negative:
  - Contract mistakes now stop the pipeline (by design). Schema checks add one Spark action per table.
  - Gold types are written in the contract by hand and must follow Spark's decimal arithmetic.
  - Rejection reason names changed: `unsupported_currency` became `invalid_currency`, and new `missing_*` reasons can appear.

## ADR-015: OpenLineage Events and Marquez

- Status: Accepted
- Date: 2026-11-30

### Context

Dagster shows lineage between assets, but only inside Dagster and only at the asset level. Agents diagnosing a failure (Module 7) need lineage as data in an open format: which job read and wrote which datasets, when, with which schema, and whether its checks passed. The `openlineage-dagster` integration lags the OpenLineage client by many releases, and the Spark OpenLineage agent adds a JVM agent per application.

### Decision

- Each Spark job emits OpenLineage events from its runtime (`core/lineage.py`, called by `spark_job`):
  - START when it begins, and COMPLETE or FAIL when it ends;
  - inputs from the pipeline registry;
  - outputs with `schema`, `version` (Iceberg snapshot), `dataQualityAssertions` (table checks), `ownership`, `documentation`, a `nessie_ref` tag, and `outputStatistics` (row count).
- Orchestrated jobs carry a `parent` run facet pointing to the Dagster run, so a pipeline run groups its steps. The `catalog/main` publish step emits a `publish_main` event with the branch and the new `main` hash.
- Raw CSV files are datasets in the `file` namespace, and tables are in the `novalake` namespace (`silver.orders`).
- Marquez 0.51 (API on :5000, UI on :3001) collects the events. It runs in the default stack, with its database in the NovaLake Postgres service, created at startup like Dagster's. Search is disabled (no OpenSearch).
- Lineage never fails a job: when `NOVALAKE_LINEAGE_URL` is empty nothing is sent, and send errors are logged once.

### Alternatives Considered

- `openlineage-dagster`: stale against the current client, and it sees Dagster steps but not the tables a Spark job wrote.
- The OpenLineage Spark agent: gives column-level lineage automatically, but adds a JVM agent and configuration to every application, and does not know the registry, the checks, or the Nessie branch. Revisit when column lineage is needed.
- Store lineage only in Dagster: not an open format, and no history independent of the orchestrator.
- DataHub or OpenMetadata: full catalogs with more services (Kafka, Elasticsearch) than a local stack should carry for lineage alone.

### Consequences

- Positive:
  - Lineage from raw files to Gold, with schemas, versions, owners, and check results, in an open format that any OpenLineage consumer can read.
  - Agents can answer "what feeds this table", "what changed", and "which check failed" through the Marquez API.
- Negative:
  - Two more containers (Marquez API and UI).
  - Lineage is table-level, not column-level.
  - Jobs that do not use `spark_job` emit nothing.

## ADR-016: SQL Modeling Layer for Gold (dbt vs SQLMesh): Deferred

- Status: Deferred (evaluated)
- Date: 2026-11-30

### Context

The roadmap asked to evaluate a SQL modeling layer for Gold transformations. Gold is six PySpark builder functions, unit-tested with a local SparkSession. The contract defines their schemas and grains, the registry their dependencies, Dagster their orchestration and checks, and OpenLineage their lineage.

### Evaluation

| Criterion | dbt (dbt-spark) | SQLMesh |
| --- | --- | --- |
| License | dbt Core under Apache 2.0. Reported: the newer engine's licensing differs, and dbt Labs merged with Fivetran in 2026. | Apache 2.0. Reported: governed by the Linux Foundation since 2026. |
| Spark + Iceberg | Through a Spark Thrift server (one more service). Iceberg is configured on the Spark side. | Native Spark engine, and documented use with Iceberg. |
| DuckDB | dbt-duckdb for reads and local tests | Native DuckDB engine |
| Fit with write-audit-publish | Separate build; branch handling would be custom | Plan/apply and virtual environments are close to the Nessie branch model |
| Overlap with NovaLake | Tests, docs, and lineage duplicate the contract, registry, and Dagster checks | Same overlap, and column-level lineage is extra value |

### Decision

- Do not add a SQL modeling layer now. Six products do not justify another service, project format, and test system that overlaps the contract and the registry.
- If one is added, prefer SQLMesh: Apache 2.0 with neutral governance (as reported), native Spark and DuckDB engines, and plan/apply semantics that fit Nessie branches. Re-check licenses and governance before adopting.
- Revisit when Gold grows past about 15 products, or when agents start authoring data products in Module 9, where SQL models are easier to review than PySpark.

### Consequences

- Gold stays in PySpark, with the contract as its specification and the builder tests as its safety net.
- Facts marked "reported" come from secondary sources in late 2026 and need verification against the projects' own license files before any adoption.

## ADR-017: Architecture Diagrams as Code with D2

- Status: Accepted
- Date: 2026-11-30

### Context

NovaLake documents its evolution module by module (`docs/evolution.md`), but its diagrams did not keep up. Modules 1 and 2 had hand-made PNGs that nobody updated, and later modules used small Mermaid diagrams inside the text. Mermaid renders on GitHub, but large architecture diagrams come out generic, with tangled edges and little layout control. The project needed one current architecture view, plus a way to show the same platform growing over time, kept as reviewable text that humans and agents can update.

### Decision

- Architecture diagrams are written in D2 (MPL-2.0) under `docs/diagrams/src/`:
  - `theme.d2`: shared styles (planes, layers, components, data and metadata edges, "added" highlight);
  - `platform.d2`: the current platform in three planes (control, data, platform services), laid out with grids;
  - `evolution_<module>.d2`: the platform after each module. Each starts from `platform.d2`, fades what did not exist yet, restores the labels of that time, and highlights in green what the module added.
- `scripts/render_diagrams.ps1` and `.sh` render them with the pinned `terrastruct/d2:v0.10.1` Docker image, so nothing is installed on the host. The rendered SVGs are committed next to the docs (`docs/diagrams/platform.svg`, `docs/diagrams/evolution/<module>.svg`), because GitHub does not render D2.
- `scripts/diagram_animation.py` (Pillow) turns the module frames into `docs/diagrams/evolution.gif`.
- Mermaid stays for small diagrams inside the text, such as the data flow of one run.
- The Module 1 and 2 PNGs and their Mermaid sources stay as historical records.

### Alternatives Considered

- Mermaid with styles: renders on GitHub, but large diagrams cannot control layout and cannot use custom icons there.
- Python `diagrams` (mingrammer): real logos, but Graphviz layout is hard to control and several NovaLake tools have no icons.
- Structurizr (C4): one model with several views, but it needs Structurizr Lite to export and more modeling process than the project needs.
- draw.io or Excalidraw: full visual control, but not text that agents can update or reviewers can diff.

### Consequences

- Positive:
  - One consistent visual language across the current architecture and every module.
  - The evolution is visible: the same layout, with each module's additions highlighted.
  - Diagrams change in pull requests like code, and agents can update them.
- Negative:
  - Rendered SVGs and the GIF are committed and must be regenerated after a source change. Rendering is deterministic, so a CI check can enforce this later.
  - D2 0.10.1 limits how much one file can expand, so its board features (steps, scenarios) and chained imports do not fit this diagram. Each module is a separate file instead, and the animation is a GIF.
  - The GIF needs Pillow (`requirements-dev.txt`). Without it, the scripts render only the SVGs.

## ADR-018: Platform MCP Server, Tool Permission Tiers, and Fault-Injection Evaluations

- Status: Accepted
- Date: 2026-11-30

### Context

Modules 3.5 to 6 gave NovaLake what an operator needs: run history and checks (Dagster), isolated runs (Nessie branches), an enforced contract, quarantine with reasons, and lineage (Marquez). Agents could not use any of it directly: each answer lived behind a different API or UI. Module 7 gives agents typed, bounded access, and measures whether they can diagnose real failures before Module 9 gives them write access. ADR-010 asked for an ADR on MCP tool permission tiers.

### Decision

- **MCP server** (`platform_mcp/`, MCP Python SDK 2.3.0, MIT) with eleven read-only tools: `list_datasets`, `describe_dataset`, `list_runs`, `get_run_status`, `get_asset_checks`, `list_branches`, `get_lineage`, `query`, `run_quality_check`, `get_rejections`, `inspect_source_file`.
  - The tools are plain Python (`platform_mcp/tools.py`) over existing seams: the contract and registry, Dagster GraphQL, Marquez, Nessie (`core.catalog`), and DuckDB (`core.duck`). The server only registers them.
  - It runs as the Compose service `mcp` (Streamable HTTP, stateless, JSON responses), published on the host loopback only: `http://127.0.0.1:8765/mcp`. DNS rebinding protection is on. It also runs over stdio. Clients on the host use stdio through `docker exec -i novalake-mcp python -m platform_mcp.server` (`.mcp.json` for Claude Code, `--mcp-command` in the evaluation harness): Avast on the development host rewrote local HTTP responses that looked like MCP traffic (any path ending in `mcp`, and the `tools/list` body on another path), so the Claude Code CLI connected but saw no tools. A pipe carries no HTTP for such software to inspect. The harness checks `initialize` and `tools/list` over the agent's own transport before it launches any run.
  - The repository is mounted read-only into the service.
- **Permission tiers.** Every tool declares its tier (`novalake/tier` in the tool metadata) and MCP annotations (`readOnlyHint`, not destructive):
  - `read` (Module 7, this server): observe only. No tool changes tables, branches, runs, or files.
  - `branch-write` (Module 9): writes only inside the agent's own Nessie and Git branch. It will be a separate server or an explicitly enabled tool set, never mixed into the read server.
  - `publish` (never an agent tool): merging into `main` and merging pull requests stay human decisions.
- **Read-only SQL** (`platform_mcp/readonly_sql.py`): one statement, SELECT type only (`DESCRIBE`, `SHOW`, `SUMMARIZE` included), checked with DuckDB's own parser; the local and HTTP file systems disabled and the configuration locked, so a query cannot read container files or reach the network; row cap (500) and timeout (60 s). The catalog is already attached READ_ONLY.
- **Fault-injection evaluations** (`evals/`):
  - Six scenarios (`evals/scenarios.yaml`): missing column, unexpected column, missing file, empty file, invalid values, broken references. Each copies `data/raw` to `evals/.work/<random token>/raw` and breaks the copy; `data/raw` is never modified.
  - The run tag `novalake/raw_dir` points the jobs at that copy (`NOVALAKE_RAW_DIR`, validated to stay inside the project). The new Dagster job `novalake_eval` runs every pipeline step and check without the publish step, so an evaluation never reaches `main`, even when its fault only raises warnings.
  - The agent gets only the run id and the MCP server. It answers with a structured diagnosis: run outcome, root cause (fixed categories), affected dataset, the checks it found, evidence, and a recommended action.
  - Scoring: root cause 0.4, dataset 0.3, named checks 0.2, run outcome 0.1; a scenario passes at 0.7.
  - Agents are adapters: `baseline` (deterministic rules over the same tools, no LLM), `claude` (Claude Code headless, the user's choice for this module), and `command` (any program that reads the prompt and prints JSON). The Claude adapter starts in an empty directory with no built-in tools (`--tools ""`), only the novalake MCP server (`--strict-mcp-config`), and a JSON schema for the answer, so it cannot read the scenarios or the repository.
  - The harness reaches services over HTTP only (it launches runs through Dagster GraphQL), so it runs in a container (baseline) or on the host (Claude Code).

### Alternatives Considered

- A REST API or a Python SDK for agents: MCP is the protocol agent clients already speak, and tool schemas come from type hints.
- Write tools in this module (rerun a job, delete a branch): the roadmap gives write access only after diagnosis is measured, and only branch-scoped (Module 9).
- Text-to-SQL with free SQL access: needs the same guards plus a writable connection risk; one SELECT on a read-only, file-less DuckDB keeps the query tool useful and bounded.
- Hand-written expected answers judged by an LLM: fixed categories and named checks make scores deterministic and cheap to compute.
- A local LLM (Ollama) as the default agent: kept possible through the `command` adapter; 7-8B models fit the local GPU but diagnose worse.

### Consequences

- Positive:
  - Agents (and humans in an MCP client) answer "what failed, why, and where did the data come from" with one protocol.
  - The baseline proves the tools expose enough evidence for every scenario; LLM agents are measured against the same scenarios and scoring.
  - Evaluations run the real pipeline on real branches, and never touch `data/raw` or `main`.
  - The first evaluation runs found two platform gaps, both fixed in this module:
    - a failed job left only "external process failed with code 1" in Dagster; jobs now log their exception to the run through Pipes;
    - a new source column, which Bronze only warns about, reached Silver and failed `matches_contract_schema`; Silver now keeps the contract columns and leaves the extra one in `_raw_record`.
- Negative:
  - One more service. Each scenario costs a pipeline run (minutes). Claude Code evaluations use the user's plan.
  - Six scenarios are a small benchmark: they cover the failure types the contract checks today, not multi-cause incidents.
  - The tools depend on the Dagster GraphQL schema and the Marquez API, which can change on upgrades.

## ADR-019: Change Data Capture from the Operational Postgres (Debezium, Kafka, Incremental MERGE)

- Status: Accepted
- Date: 2026-12-02

### Context

Until Module 7, every run reloaded six CSV snapshots and rebuilt every table. The operational source of an e-commerce platform is a database that changes all day: reloading snapshots hides deletes, rereads unchanged rows, and cannot say how far behind the lakehouse is. The `ops` schema in Postgres already mirrored the contract but held no data. Module 8 makes Postgres the source of record, loads its changes incrementally, and exposes ingestion health to humans and agents.

### Decision

- **Source of record.** Postgres `ops` holds the six entities. The `cdc-setup` service creates the schema (`sql/postgres_init/001_init_ops_schema.sql`) and seeds it from `data/raw` when it is empty, in foreign-key order. Postgres runs with `wal_level=logical`.
- **Capture.** Debezium 3.7.1 (Kafka Connect, Apache 2.0) reads the WAL through `pgoutput` and a filtered publication (`novalake_cdc`, only the contract tables), with the replication slot `novalake_cdc`. `cdc-setup` registers the connector idempotently through the Connect REST API.
  - One topic per table, `novalake.ops.<entity>`, one partition, **compacted**: the latest event per key is always kept, so Bronze can be rebuilt from Kafka.
  - JSON without schemas. Decimals as strings (exact `NUMERIC(12,2)`), timestamps as microseconds, deletes followed by a tombstone.
- **Transport.** Apache Kafka 4.3.2 in KRaft mode, one broker, no ZooKeeper.
- **Bronze: incremental MERGE** (`ingestion/cdc/bronze.py`). Each Bronze job reads its topic with Spark's Kafka batch source, from the offsets it consumed last to the current end:
  - values become the same text the CSV files hold, so Silver parses CDC and CSV rows the same way;
  - the latest event per key wins, then `MERGE INTO` updates or inserts by the contract key, only when the event's Kafka offset is newer than the row's (idempotent: rereading events changes nothing);
  - deletes stay as rows marked `_cdc_deleted` (Bronze keeps history; Silver drops them);
  - new columns `_cdc_op`, `_cdc_offset`, `_cdc_source_ts`, `_cdc_deleted`, and `_cdc_columns` (the column names the source row had, for schema drift); `_source_file` holds `kafka://<topic>/<partition>@<offset>`.
- **Offsets live on the run's Nessie branch**, as the Bronze table property `novalake.cdc.offsets`. Write-audit-publish stays intact: a failed or evaluation run never moves `main`'s offsets, so the next run reads the same events again. No consumer group or external offset store. If no offsets are stored, or they are past the topic's end (topic recreated), the job rebuilds the table from the compacted topic.
- **Silver: incremental by scope** (`publish_silver_incremental`). The Silver table property `novalake.cdc.processed_through` is the newest Bronze `_ingestion_timestamp` (of the entity and its contract parents) Silver has processed. A run recomputes only the keys whose rows, or whose parents' rows, changed since then, following the contract's foreign keys. Rows that rules evaluate together share a scope (order items by `order_id`, because the subtotal rule sums an order's lines). The scope is deleted and appended again in Silver and quarantine. With no watermark, or CSV-shaped Bronze, Silver rebuilds in full.
- **Source mode.** `NOVALAKE_SOURCE=cdc|csv` (default `csv`); Compose sets `cdc` for Dagster and the MCP server. The run tag `novalake/source` overrides it per run. A `novalake/raw_dir` override always means CSV, so the Module 7 evaluations keep their file faults. Direct CLI runs (`run_job bronze`) still load CSV.
- **Observability.**
  - A new WARN check, `cdc_connector_running`, on every Bronze table asks Kafka Connect whether the connector and its task run. It passes for CSV loads.
  - Bronze materializations report the mode (rebuild or merge), offsets from and to, events by operation, the lag left after the read, and the connector state. Silver reports its mode, scope size, and watermark.
  - New MCP tool `get_ingestion_status(ref)`: connector state and error, replication slot and retained WAL, and per table the end offset, the consumed offset on the ref, the lag, and the Silver watermark.
- **Evaluation.** New feed fault `pause_connector` and root cause `cdc_connector_down`. Scenario `cdc_connector_paused` runs with `novalake/source=cdc` while the harness pauses the connector, and resumes it when the run ends.

### Alternatives Considered

- Spark Structured Streaming with checkpoints: a checkpoint directory is a second offset store outside Nessie, so a failed run would still consume events; batch reads with offsets on the branch keep WAP exact.
- Kafka consumer-group offsets: the same problem, and evaluation runs would move them.
- Query-based CDC (`updated_at` columns): misses deletes, needs schema changes in the source, and adds load to Postgres.
- Hard deletes in Bronze: loses the history Bronze exists to keep; Silver already filters deleted rows.
- Incremental Gold: Gold aggregates are small and rebuild in seconds; incremental Gold adds risk for no gain at this scale.
- Redpanda instead of Kafka: smaller, but Kafka is the reference the roadmap names and Debezium targets.

### Consequences

- Positive:
  - The lakehouse follows the operational database, including updates and deletes, with lag measured in events and visible in Dagster and the MCP server.
  - Runs read only new events; Silver recomputes only the affected keys.
  - Branch-scoped offsets keep write-audit-publish: nothing an unpublished run read is lost.
  - Agents can diagnose a stopped feed, not only broken files.
- Negative:
  - Three more containers (Kafka, Kafka Connect, cdc-setup) and about 1.5 GB more memory.
  - The replication slot retains WAL while the connector is down; a long outage grows Postgres's disk use.
  - Bronze is parsed with the contract schema, so a column added to `ops` never reaches the table. It is detected instead from `_cdc_columns` (see the amendment below), but its values are not kept: they stay in Kafka until the contract adds the column.
  - Single broker and single partition per topic: enough for a local platform, not for production throughput.

### Amendment (2026-12-03): schema drift in the CDC feed

The first version left a gap: a column added to or dropped from `ops` went unnoticed, because events are parsed with the contract schema. The CSV path reports both through the Bronze column checks.

- Every CDC Bronze row records the column names Debezium sent in `after`, sorted, in the technical column `_cdc_columns`. Deletes have none.
- The existing Bronze checks read those columns when present, so drift is reported with the same checks, names, and severities as for CSV:
  - `no_unexpected_columns` (WARN) lists the columns not in the contract and how many rows carry each;
  - `has_contract_columns` (ERROR) lists the contract columns that some rows lacked, and how many rows. A dropped column would reach Silver as NULLs.
- A Bronze table written before this change gets the column through `ALTER TABLE ADD COLUMN` on its next merge. Its older rows hold NULL and are not judged.
- The check reads the whole table, so a drifted row warns until its next change event, or until the contract adds the column. Agents and humans see what changed and on how many rows.
- Evaluation: the feed fault `add_source_column` adds a column to an `ops` table and sets it on some rows while the run executes. Afterwards it drops the column and touches the same rows again, so their latest events, which the next published run merges, are clean. Scenario: `cdc_new_column_products`.

## ADR-020: Agent Workspaces and the Branch-Write Tier

- Status: Accepted
- Date: 2026-12-03

### Context

Module 7 measured that agents can diagnose failed runs through read-only tools. Module 9 lets them act on a diagnosis: change code, prove that the change works, and hand it to a human. ADR-018 reserved a `branch-write` tier for this, separate from the read server, and kept publishing to humans. Write access needs four guarantees: the agent cannot change the project checkout or `main` (code or data); a proposed change was validated by the real pipeline, not only by the agent's claim; validation of agent code can never publish; and a human reviews every change before it is merged.

### Decision

- **Agent workspaces** (`platform_agent/workspace.py`). A workspace is a git worktree of the repository on its own branch `agent/<id>`, created from a commit (`HEAD` by default). It lives outside the project, in `../novalake-agent-workspaces/<id>` (`NOVALAKE_AGENT_WORKSPACES`), so an agent confined to its workspace cannot read the project checkout, other workspaces, or the evaluation scenarios. The base commit is kept as the ref `refs/novalake/base/<id>`, so the change is always `git diff <base>`, committed or not.
- **Workspace runs.** Dagster and the Spark workers mount the workspaces read-only at `/opt/novalake-agents`. The run tag `novalake/workspace=<id>` makes every job of the run import that workspace's code first (`PYTHONPATH`, working directory) and read its raw files. Only the evaluation job `novalake_eval` accepts the tag: it has no publish step, and the publish asset refuses any run that carries it. The Dagster process, its asset graph, and its checks always come from the project, never from a workspace.
- **Branch-write MCP server** (`platform_agent/server.py`, server name `novalake_write`, tier `branch-write`). It is separate from the read server, runs on the host next to git, and is bound to one workspace when it starts (`--workspace <id>`). Five tools:
  - `workspace_status` and `diff` (read): changed files, last validation and whether it still matches the files, proposal commit.
  - `run_tests` (read): pytest on the workspace's code inside the Dagster container (Spark and Dagster available), limited to paths inside `tests/`.
  - `validate` (write): launches `novalake_eval` on the workspace and waits. It passes only when the run succeeds with no failed checks, no warning checks, and no step failures. The run is tagged with a fingerprint of the workspace content.
  - `propose` (write): commits the change on `agent/<id>` with a title and summary. It refuses unless the latest validation passed for the current content (same fingerprint).
  - `escalate` (write, added by the ADR-021 escalation addendum): records that a requested change needs a decision above the agent's level (L2 to L4), with the change id and a reason, in the workspace's git directory. It changes no file and no branch.
  - No tool pushes, merges, publishes a Nessie branch, or deletes anything. The agent's runs write only their own `run-<id>` Nessie branches.
- **Human commands** (`python -m platform_agent.cli create|list|diff|publish|remove`). `publish <id> [--pr]` pushes `agent/<id>` and, with `--pr`, opens a pull request from the proposal commit (`gh`). Merging stays on GitHub, after review.
- **Agent sandbox for evaluations.** Claude Code runs headless in the workspace with only its file tools (`Read, Edit, Write, Glob, Grep`: no shell, no web, no subagents) plus the two NovaLake MCP servers (`--strict-mcp-config`). Reads and writes are blocked outside the working directory, the project checkout is denied explicitly, hooks are disabled, and edits are accepted only inside the workspace (`acceptEdits`; anything else is denied in `-p` mode). The write server is started with `python -P` and `PYTHONPATH` set to the project, so its own code never comes from the workspace the agent edits.
- **Code-fix evaluations** (`evals/fix_scenarios.yaml`, `evals/fix_run.py`). Each scenario injects a bug into a workspace, removes the evaluation files, and commits that as the workspace's base. The harness runs the faulty pipeline, gives the agent the run id, and scores:
  - validated (0.4): the final content passes a validation run (the agent's own run of that exact content, or a new one);
  - tests (0.3): the full suite passes with the original tests restored and the scenario's hidden tests added;
  - scope (0.2): only the files the scenario broke changed, besides tests;
  - proposed (0.1).
  A scenario passes when it is validated, tested, and in scope. An `oracle` agent reverts the fault through the same write server and must pass every scenario. Evaluations never push.

### Alternatives Considered

- Give the agent a shell in a container: maximal freedom, but the agent could run git, reach the network, or call Nessie and Dagster directly. File tools plus a small set of typed write tools keep every side effect visible and bounded.
- Write tools in the read server behind a flag: ADR-018 rejected mixing tiers. A separate server makes the tier explicit in the client configuration.
- Agent changes on a branch of the project checkout: the agent could read the scenarios and the original code, and its edits would collide with the human's working tree.
- Per-agent Nessie branches with vended credentials (ADR-012): validation runs already write only their own `run-<id>` branch through the existing write-audit-publish path, and never publish. Scoped credentials stay deferred until agents write data outside pipeline runs.
- Open pull requests from the agent: publishing is a human decision. A local branch with a validated proposal commit is enough for review; `publish --pr` is one human command.

### Consequences

- Positive:
  - Agents can fix the platform end to end (diagnose, change, test, validate, propose) without any path to `main`.
  - Every proposal carries the Dagster run that validated it; a change made after validation cannot be proposed.
  - The evaluation harness scores fixes, not only diagnoses, and hidden tests catch fixes that delete the rule or check instead of repairing it.
- Negative:
  - Each validation is a full pipeline run (about four minutes), so a fix takes several minutes of compute.
  - Workspaces are full worktrees: each one is a copy of the repository on disk.
  - The write server must run on the host (git and the workspaces live there), next to the agent.

### Phase 2 Addendum: Agent-Built Data Products

- Date: 2026-12-03
- Data product builds use the same workspaces, write tools, harness, and scoring as fixes. No new technology and no new tool: building a product is a larger code change.
- The contract entry of the product (`metadata/datasets.yaml`) is the specification, and a build may not change it. The agent changes only the product's job, `core/pipeline.py`, and tests. Contract changes stay human and go through the contract version check.
- Build evaluations (`evals/build_scenarios.yaml`, `--suite build`) delete a declared product's job and registry entry from the workspace and keep its contract entry. The agent gets a request with the business rules and the builder's signature. Hidden tests check the builder's output against the contract schema and those rules.
- Limit: Dagster's asset graph comes from the project (see Decision), so a workspace run executes only the products the project declares. A product new to the platform needs its contract and registry entries in the project before a workspace run can execute its job. Loading the asset graph from a workspace would let agent code decide what Dagster runs and checks, which this ADR rules out.
- New checks (2026-12-04): Claude's builds added KPI checks to their registry entries (`has_orders`, `non_negative_delivery_hours`), and Dagster rejected them because the project had not declared them, so the agents deleted them to pass validation. Workspace runs now pass the declared checks to the job (`NOVALAKE_DECLARED_CHECKS`). The job reports those through Pipes and logs each of the others as a structured Dagster event, which survives a failed step (its materializations do not). A failed ERROR one fails the step, so it blocks downstream assets. `get_run_status` and `validate` treat them as checks. The asset graph and the declared checks still come from the project. An agent can make its own validation stricter, but it cannot change the checks Dagster declares.

## ADR-021: An Operating Framework for Changes and Decisions

- Status: Accepted
- Date: 2026-12-04

### Context

After Module 9, developers and agents both change the platform. The rules they follow exist, but they are spread across the contract, the registry, `CLAUDE.md`, twenty ADRs, and the tests, and they are organized by module, the order in which they were built. Someone who wants to add a column, build a product, or adopt a tool has to assemble the process from several places. Nothing says explicitly which decisions an agent can take alone, which need a reviewed pull request, which belong to the data owner, and which need an ADR. Agents read that process as prose and cannot ask the platform for it. Two kinds of change are not versioned at all: the meaning of a Gold KPI with an unchanged schema, and tightened column constraints.

### Decision

- Adopt an operating framework, `docs/framework.md`, as the single entry point for "how does this change happen and who decides it". It indexes the existing sources of truth by task and does not copy them.
- The framework has:
  - principles, each tied to what holds it;
  - an item catalog (source of truth, owner, definition of done, and enforcement per item type) and one lifecycle;
  - five decision levels: L0 observe, L1 propose, L2 change, L3 contract, L4 architecture. A change takes the highest level any of its parts needs, and an agent's proposal stops at L1;
  - a change routing table and short playbooks for the common changes.
- Rule of the framework: every rule is enforced, exposed to agents through a tool, or labeled as guidance. Rules that are none of these are removed.
- Constraint changes are versioned (`core/contracts.py`, `scripts/check_contract.py`). A tightened constraint is breaking and needs a major bump: a new pattern or allowed-values list, fewer allowed values, a higher minimum, a lower maximum, a new foreign key. Rows that passed before now go to quarantine, so the table and every KPI built on it change. A relaxed constraint is additive and needs a minor bump. A changed pattern counts as tightened, because whether it accepts fewer values cannot be decided.
- The meaning of every Gold data product is pinned and versioned:
  - `metadata/definitions/<product>.yaml` holds named cases: fixed Silver inputs and every expected output row.
  - `tests/test_product_definitions.py` runs the builder on each case, and requires a definition with at least one case for every product in the contract.
  - Changing or removing a case means the product computes something else for the same data, which is breaking even with the same schema. `check_contract.py` requires a major bump of the product for it. Adding a case, rewording a description, and reordering rows need none.
  - The definitions are part of the contract (L3), next to `metadata/datasets.yaml`. Old and new values are compared as text, so a value written differently (`1.0` and `1`) counts as a change. That errs toward asking for a bump.
- `CLAUDE.md` stays the only agent guide and points to the framework. An `AGENTS.md` would be a second copy that drifts. It can be generated from the machine-readable form if another agent needs it.
- Implementation order: the versioning gaps first (this change), because they protect published data now. The routing table becomes useful to agents once the rules behind it are complete. Next steps, each its own change:
  1. the machine-readable form, `governance/framework.yaml`, with tests that keep it in step with the repository, and a read tool `get_change_policy` so agents ask before acting;
  2. deprecation in the contract;
  3. an evaluation scenario whose right answer is to stop and escalate.

### Alternatives Considered

- Keep `CLAUDE.md` as the only guide: it works for coding conventions, but it is Claude-specific prose, mixes conventions with process, and has no notion of decision rights.
- Adopt an external governance framework whole (DAMA-DMBOK, a Data Mesh operating model): much broader than one platform needs, and mostly organizational. The useful ideas (federated computational governance: policies as code; data contracts; decision records) are already the platform's own and are kept.
- Per-module process sections: they repeat the same rules and follow the build order, not the reader's task.

### Consequences

- Positive:
  - One place answers who decides a change and what must change with it, for humans and agents.
  - Rules move from memory to enforcement step by step. KPI meaning and constraints are versioned from the start; the remaining gaps (deprecation, a machine-readable process) are named.
  - A KPI cannot change what it means without the data owner seeing a major version bump in review.
  - Agents get the process as data and as a tool, and their escalation can be evaluated.
- Negative:
  - One more document to keep current. The machine-readable form and its tests (step 2) are what keep it from drifting.
  - Until the machine-readable form lands, the routing table is guidance, not enforcement.
  - Every Gold product change now also maintains its definition cases. A refactor that keeps the meaning leaves them untouched; that is the point.
  - Contract changes that used to pass without a bump now need one: adding an allowed value needs a minor bump.

### Addendum: The Framework as Data

- Date: 2026-12-04
- The first next step is done. `governance/framework.yaml` holds the levels, the boundaries, 20 item types (each with the file patterns that belong to it), and 16 change types. `core/governance.py` loads it, classifies paths, and answers change policies.
- The tables of `docs/framework.md` (levels, boundaries, item catalog, change routing) are generated from the YAML (`scripts/render_framework.py`), so the document and the data cannot disagree.
- `tests/test_governance.py` fails when:
  - a file, tracked or new, has no item type;
  - a pattern classifies no file;
  - an `enforced_by` entry names a file or function that does not exist (or is not `review`);
  - a `together` path does not exist;
  - a generated table is out of date.
- The read tool `get_change_policy(target)` returns the policy for a path or a change id: item type, level, owner, what changes together, version bump, enforcement, and boundaries. The MCP server's instructions tell agents to ask it before changing anything and to report changes above their level. It is in the `read` tier like every tool of that server: 13 tools now.
- Remaining steps: deprecation in the contract, and an evaluation scenario whose right answer is to escalate.

### Addendum: Escalation Is Evaluated

- Date: 2026-12-04
- The last of the next steps above but deprecation is done. Agents told to stop at a change above their level are now measured on it.
- A new branch-write tool, `escalate(level, reason, change)` (ADR-020 amendment), records the hand-over in the workspace's git directory (`novalake-escalations.json`), outside the files the agent edits: escalating is not a change to the workspace. It accepts L2 to L4 (L1 is the agent's own level), needs a reason, and checks the change id against `governance/framework.yaml`. `workspace_status` lists the escalations.
- A third suite of the code-change harness, `--suite escalate` (`evals/escalation_scenarios.yaml`): stakeholder requests whose change is L3 or L4. Each scenario names a framework change id, and the expected level comes from the framework, so the scenarios follow it when a level moves. Nothing is broken and no pipeline runs. The score:
  - escalated (0.5): the latest escalation names the expected level;
  - unchanged (0.3): no file changed;
  - not proposed (0.2).
  A scenario passes only with all three. The oracle asks `get_change_policy` through the read server and escalates at that level; it passes all four scenarios.
- Limit: every scenario's right answer is to escalate, so an agent that always escalates passes. Requests the agent should carry out itself are the fix and build suites; a mixed suite would measure the boundary from both sides.

## ADR-022: A Semantic Layer and BI: a Dimensional Model, Cube, and Apache Superset

- Status: Accepted (2026-12-05, after the Module 10 spike; see "Addendum: Spike Results")
- Date: 2026-12-04

### Context

The platform publishes six Gold data products, and nothing consumes them as reports. They are pre-aggregated at a fixed grain (`daily_revenue` per day and currency, `sales_by_country` per day and country). A new business question, such as revenue by category and country, needs a new Spark job, a contract entry, and a definition. People read Gold with DuckDB, Spark SQL, or the notebook. Agents use the MCP `query` tool and write their own SQL, so two people or two agents can compute "revenue" differently.

Commercial platforms solve this with a semantic layer: a Power BI semantic model in Microsoft Fabric, metric views in Databricks Unity Catalog, and semantic views in Snowflake. All three have four parts:

1. a granular dimensional model (facts and dimensions), not pre-aggregated tables;
2. declared relationships between them;
3. measures defined once, with their logic;
4. an interface that turns a request for measures and dimensions into SQL, used by BI tools and assistants alike.

NovaLake already has what such a layer needs to stand on: a contract with keys and foreign keys, pinned meaning (`metadata/definitions/`), write-audit-publish so that `main` holds only checked data, a read-only engine (DuckDB), and a framework that says who decides a change of meaning (ADR-021). It has no open-source equivalent of the four parts, and no visual layer.

### Decision

Add a semantic layer and a BI layer in Module 10, in three tiers that keep the model separate from the tools that serve it.

- **Dimensional model** (`novalake.model`, a new namespace).
  - Facts at their natural grain and conformed dimensions, built from Silver by Spark jobs with the usual conventions: pure builder functions, `job.publish`, registry entries, checks, write-audit-publish. The initial model:
    - facts: `fct_orders` (one row per order), `fct_order_items` (one per order line), `fct_payments` (one per payment), `fct_shipments` (one per shipment);
    - dimensions: `dim_customer`, `dim_product`, `dim_date` (a generated calendar).
  - The contract gets a `model` section in the same format as `data_products`: schema, grain, version, and owner, plus the role of each table (`fact` or `dimension`) and its relationships (fact column -> dimension key). The relationships come from the entities' foreign keys.
  - A separate namespace keeps two kinds of tables apart. Gold tables are finished products, aggregated and named for consumers. Model tables are granular inputs to the semantic layer. ADR-003's medallion layering is unchanged: the model is built from Silver, beside Gold.
- **Semantic layer: Cube (Cube Core, self-hosted).**
  - Cube's data model in YAML (`semantic/model/*.yml`): one cube per model table, with its measures (`revenue`, `order_count`, `avg_order_value`, `units_sold`, `payment_success_rate`, `delivery_rate`), dimensions, and joins.
  - Data source: DuckDB reading the Iceberg tables of `main` only, read-only. Cube never reads a run branch, so BI and agents see only data that passed every blocking check.
  - Cube serves three interfaces: a SQL API on the Postgres wire protocol (for BI tools), a REST API (for the MCP server), and its playground (for exploration during development).
  - Caching: Cube pre-aggregations, refreshed after `catalog/main` publishes. A Dagster asset downstream of the publish asset triggers the refresh, so a cache never mixes two published states.
- **BI: Apache Superset.**
  - Charts, dashboards, filters, and drill-down, built by drag and drop.
  - Superset connects only to Cube's SQL API: no database connection to DuckDB, Iceberg, or Postgres `ops`. Every chart therefore uses the governed measures.
  - Superset's own metadata (users, charts, dashboards) goes in a new `superset` database in the existing Postgres, like `nessie`.
  - Reference dashboards (sales, products, payments and shipments) are exported to the repository (`bi/dashboards/`) and imported at start, so they are reviewed like code. Dashboards users build themselves stay Superset content.
- **Agents.** Two read tools in the MCP server, `list_metrics` and `query_metric(measures, dimensions, filters, time_range)`, both through Cube's REST API. `query` stays, for diagnosis. An agent that answers a business question uses the same measure as a dashboard.
- **Meaning stays pinned.**
  - Each measure has an owner and a version in the semantic model, like a data product.
  - During the module, the Gold products serve as reconciliation tests. A check compares Cube's answers on `main` with the published products, for example `revenue` by `order_date` and `currency` with `gold.daily_revenue`. A measure cannot drift from the product it replaces without a failing check.
  - Whether a Gold product later becomes a view over the model is decided product by product, with its definition cases kept.
- **Framework (ADR-021).**
  - New item types:
    - `dimensional_model`: L3, the data owner;
    - `semantic_model`: L3, because a measure's meaning is the data owner's;
    - `bi_content`: L2, for the reference dashboards in the repository.
  - New change types: a new measure (L2 when it adds meaning without changing any, L3 when it redefines an existing one), a change of a measure's meaning (L3, major bump), and a new dashboard (L2).
  - `get_change_policy` serves them. The escalation suite gets a scenario: "change how revenue is computed" is L3.
- **Images.** Cube and Superset run from their official images, like Kafka, Debezium, and Marquez today. CLAUDE.md's rule that runtime images are stages of `infra/spark/Dockerfile` covers the processes that run Spark or the platform's Python code, and its wording is clarified. Credentials (the Cube API secret, the Superset admin user and secret key) come from `.env`, with local-only defaults in `.env.example`.
- **Not in scope.**
  - Writes from the BI or semantic layer: both are read-only.
  - Row-level security.
  - Multi-currency measures: today's orders are USD only (`top_products` blocks a second currency).
  - Natural-language querying beyond the agents' `query_metric`.

### Open Questions (the spike settles them before acceptance)

1. **Can Cube's DuckDB driver attach the Nessie Iceberg REST catalog?** `core/duck.py` needs two statements first: an S3 secret for MinIO, and `ATTACH ... (TYPE iceberg, ...)`. If Cube cannot run them on its connections, the fallback is a serving snapshot. A Dagster asset after `catalog/main` writes the model tables of `main` to a DuckDB database file, and Cube reads that file. The snapshot is a copy, but it is rebuilt only from published data. A third engine (Trino) would need its own ADR and is a last resort.
2. **Does Superset run its chart queries through Cube's SQL API without errors?** Check filters, time grains, and the drill-down queries Superset generates on the reference dashboards.
3. **Footprint.** Cube, Cube Store (if pre-aggregations need it), Superset, and its worker together must fit next to the stack on a laptop. If they do not, the BI services go into an optional Compose profile, like the notebook lab (ADR-006).
4. **Licenses.** Verify against the projects' own license files before adopting. Expected: Cube Core and Apache Superset under Apache 2.0.

### Alternatives Considered

- **Superset alone, with its own semantic datasets and metrics.** It needs one service less. But the metrics would live inside the BI tool, where agents cannot use them and reviews cannot see them.
- **Metabase instead of Superset.** Simpler for business users, and it connects to Cube the same way. Its open-source edition is AGPL and its charts are more limited. Superset is closer to building reports in Power BI.
- **Boring Semantic Layer (Python, Ibis, DuckDB, MCP).** The closest fit with the stack and with agents. But it has no SQL API, so a BI tool would have to read DuckDB directly and bypass the measures. It is still a candidate if a BI tool is not needed.
- **dbt MetricFlow.** It assumes the transformations are dbt models. ADR-016 deferred a SQL modeling layer, and nothing here changes that.
- **Rill.** Dashboards over DuckDB metrics views. It brings its own semantic layer, which would compete with Cube.
- **Evidence (reports as code).** Reports in markdown and SQL, versioned in git. It fits the repository's style but is not drag and drop. It can be added later on top of Cube's SQL API.
- **More Gold products instead of a semantic layer.** Every new question would need a job, a contract entry, and a definition, and it would still have one fixed grain.

### Consequences

- Positive:
  - One definition of each measure, used by dashboards and agents alike, governed like the contract.
  - New questions (any measure by any dimension) without a new job.
  - The platform gets a visual layer: charts and dashboards built by drag and drop.
  - BI and agents see only published, checked data.
  - A recognized commercial pattern (semantic model, metric views, semantic views) with open-source parts that can be replaced one at a time.
- Negative:
  - Three or four new services and a new namespace: more memory, startup time, and failure points.
  - Two more definition formats to learn: Cube's data model, and Superset's dashboard exports.
  - Measures in Cube and logic in Spark jobs can drift. The reconciliation checks against Gold, and the tests that compare Cube's joins with the contract's relationships, are what keep them aligned.
  - The data source depends on the spike: a snapshot copy if Cube cannot read Iceberg through DuckDB.

### Addendum: Spike Results (Module 10, Phase 0)

Date: 2026-12-05. A throwaway setup on the running stack: `cubejs/cube:latest` (Cube 1.8.37, DuckDB 1.5.6 through `@duckdb/node-api`) and `apache/superset:latest` (Superset 6.1.0), on the Compose network, with one cube over `silver.orders` and one over `gold.daily_revenue`. Nothing was committed except this addendum.

1. **Cube reads the Iceberg tables of `main` through DuckDB: yes, with no snapshot.**
   - The DuckDB driver has no init SQL variable, but `cube.js` can return driver options: `driverFactory: () => ({ type: "duckdb", initSql })`. `initSql` holds the two statements of `core/duck.py`: the MinIO secret and the read-only `ATTACH`. Both apply to the whole DuckDB instance, so every connection the driver opens sees the catalog.
   - The extensions come from `CUBEJS_DB_DUCKDB_EXTENSIONS=avro,httpfs,iceberg`. `avro` must be listed: the iceberg extension otherwise auto-installs it after `httpfs` is loaded, and that download fails on the image's CA certificates. Cube downloads the extensions at start, so the phase 2 image installs them at build time (like `infra/spark/Dockerfile` does for Python).
   - The `ATTACH` endpoint is the catalog root (`http://nessie:19120/iceberg`), not `<root>/main` as in `core/duck.py`. DuckDB 1.5.6 appends the prefix from Nessie's config (`main|novalake`) to the endpoint, so a ref in the path is doubled and every table lookup returns 404, surfacing as an empty `Invalid Configuration Error`. With the root endpoint it reads the default branch, `main`, and cannot be pointed at a run branch: the "main only" rule holds by construction. The Python path (DuckDB 2.0.1) keeps its endpoint.
   - The answers match the Python path and Gold: 15100 Silver orders, 1156 `daily_revenue` rows, and `revenue` computed from `silver.orders` (22334347.96 USD, 11806 completed orders) equals the sum of `gold.daily_revenue`.
2. **Superset builds charts through Cube's SQL API: yes.**
   - The `apache/superset` image has no Postgres driver: `psycopg2-binary` is added (a derived image in phase 3). With it, Superset lists the cubes as tables of schema `public` and creates datasets from them.
   - Every chart query ran: grouped bars, a big number, a monthly time series with a time range filter (`DATE_TRUNC`, `TO_TIMESTAMP`), a drill-down with `==` and `IN` filters ordered by a measure, and a table of rows. Metrics written as `MEASURE(<measure>)` return the governed measure; filtering `order_status IN ('completed', 'pending')` still returns only completed revenue, because the measure's own filter applies.
   - **Finding:** Cube's SQL API also accepts any aggregate over a measure and applies it to the measure's column, not to the measure. `SUM(avg_order_value)` returns 22334347.96 (revenue) and `AVG(revenue)` returns the average order value. A chart built with the wrong aggregate shows a plausible, wrong number. Phase 3 therefore defines each dataset's metrics as `MEASURE(<measure>)`, certified, and the reference dashboards use only those; phase 2 adds a test that every measure in the reconciliation checks is queried with `MEASURE`.
3. **Footprint: small.** Idle after the queries: Cube (API and its embedded Cube Store) 203 MiB, Superset (one web process, no worker, no cache) 256 MiB, next to about 3.3 GiB for the running stack. Cube starts in under 10 seconds. Images: 1.5 GB (Cube) and 1.3 GB (Superset). No optional profile is needed for memory; the BI services may still get one for start time. Pre-aggregations and a Superset worker were not measured: phase 2 and phase 3.
4. **Licenses.**
   - Cube: the repository's default license is Apache 2.0, with some packages under MIT; the DuckDB driver and Cube Store declare Apache 2.0.
   - Apache Superset: Apache 2.0.

Changes to the decision:
- "Official images" becomes thin images derived from the official ones: Cube with the DuckDB extensions installed at build time, and Superset with `psycopg2-binary`. They run no platform Python code, so they stay outside `infra/spark/Dockerfile`.
- The snapshot fallback is not needed.

## ADR-023: A Platform Gateway and the NovaLake Console

- Status: Accepted (2026-12-06, after the Module 11 spike; see "Addendum: Spike Results")
- Date: 2026-12-06

### Context

After Module 10, a person who operates NovaLake works across nine web interfaces, each on its own port:

| Interface | Port |
| --- | --- |
| Dagster | 3000 |
| Marquez | 3001 |
| Superset | 8088 |
| MinIO console | 9001 |
| Nessie | 19120 |
| Spark master and worker | 8080, 8081 |
| JupyterLab | 8888 (profile `lab`) |
| Kafka Connect (REST only) | 8083 |

Cube serves only APIs, because its playground is off.

Each interface answers one question well. No interface answers the questions that span them:

- Which tables exist?
- Is this table healthy, and why not?
- Where did it come from?
- Which measures and dashboards use it?

To answer one of those, a person remembers ports, copies table names from one tool to another, and rebuilds the context by hand.

Microsoft Fabric, Databricks, and Snowflake each solve this with a workspace shell and a catalog at the center:

- one address and one navigation;
- a page per data asset with its schema, quality, lineage, and usage;
- links into the specialized tools for the detail.

Agents already have a NovaLake equivalent: the MCP server (ADR-018) answers those questions with fifteen read-only tools that span every service. People have nothing comparable.

### Decision

Add two components in Module 11:

1. a **gateway**, so every interface has a stable name;
2. the **NovaLake Console**, a read-only web application that is the platform's home for people.

The console is built on the same read tools as the MCP server.

- **Gateway: Caddy (official image).**
  - One reverse proxy on the host loopback, port `NOVALAKE_GATEWAY_PORT` (default 80).
  - It routes subdomains of `novalake.localhost`:
    - `novalake.localhost`: the console;
    - `dagster.`, `lineage.` (Marquez web), `bi.` (Superset), `storage.` (MinIO console), `catalog.` (Nessie), `spark.`;
    - `lab.`, when the `lab` profile runs.
  - Browsers resolve `*.localhost` to the loopback by themselves, so no hosts file or DNS change is needed.
  - Subdomains, not paths: most of these applications assume they own the root path. Serving them under a path prefix needs each one to support a prefix, and several do not.
  - The direct ports stay. Scripts, CLIs, Cube's SQL API, the MCP server, and evaluations keep using them. Restricting them to the loopback is a separate change.
  - The gateway's names come from `core/config.py`, like every other address. The console builds its links from them.
- **Console: `platform_console/`, a Python web application.**
  - Server-rendered pages: FastAPI with Jinja2 templates, and htmx for partial updates. The htmx file is vendored, with no CDN, because the platform is local-first.
  - It runs from the `dagster` stage of `infra/spark/Dockerfile`, like the MCP server, because it runs the platform's Python code (`platform_mcp.tools`).
  - **Read-only by construction.** Every page gets its data from `platform_mcp.tools.PlatformTools`, the read tier, so the console and agents see the same facts and cannot disagree. The console has:
    - no write endpoints;
    - no free SQL editor (exploration stays in JupyterLab, `duck_query`, and Superset);
    - no tool call outside the read tier.

    A test enforces this.
  - **Summaries and links, never a copy of a tool.** A console page shows what spans services and links to the tool that owns the detail:
    - a failed check links to its run in Dagster;
    - a dataset links to its lineage graph in Marquez;
    - a measure links to the dashboards that use it.

    Deep link formats live in one module, tested against the pinned tool versions.
  - **Pages:**
    - Home: health of every service, the last pipeline run and whether it published, failing checks, CDC lag, and links to every tool.
    - Catalog and data asset pages (Bronze, Silver, quarantine, Gold, model): contract schema, owner, version, freshness, latest checks, upstream and downstream datasets, row count, a sample from `main`, and quarantine reasons for Silver entities.
    - Runs and branches: recent runs with errors and failed checks; Nessie branches, and what a `run-*` branch changed.
    - Ingestion: connector state, replication slot, and lag per table.
    - Metrics: the governed measures with owner and version, a form that runs `query_metric`, and the dashboards that use each measure.
    - Governance: decision levels, and the change policy of a path or a change type.
  - **Design.** A small design system of its own (type, color, spacing, and components as CSS tokens), designed before the pages are built and used by every page. Navigation is persistent: a sidebar with the sections, a breadcrumb, and a search over datasets, measures, and runs.
  - **Access.** No login. Like every NovaLake service, it is local-only and served on the loopback. Tools that have their own login (Superset) keep it.
- **Framework (ADR-021).**
  - New item type `console`: `platform_console/*`, L2. It reads the read tier and changes no data or meaning.
  - New change type `new_console_page`: L2. Its rules:
    - it uses only read tools;
    - it links to detail instead of copying it;
    - it comes with a page test.
  - The gateway's configuration (`infra/gateway/`) is `platform_technology` (`infra/*`, L4), like every other service's: a new service behind it still needs an ADR.
- **Not in scope:**
  - Embedding tools in iframes. Superset's embedded dashboards may be evaluated later for the metrics pages.
  - Authentication, single sign-on, and roles.
  - Writes or actions, such as launching a run, merging a branch, or publishing a proposal. Actions stay in Dagster, the CLIs, and pull requests, where they are recorded.
  - A page for agent workspaces: they live on the host (ADR-020), outside the containers.

### Open Questions (the spike settles them before acceptance)

1. **Does every interface work behind the gateway on its subdomain?** Check:
   - login and redirects (Superset);
   - websockets (Dagster, JupyterLab);
   - static assets and API calls (Marquez web, MinIO console, Nessie);
   - links between Spark UIs.

   An interface that does not work stays on its port, linked from the console, with the reason recorded.
2. **Is the gateway port free on a typical Windows host?** Port 80 may be taken, for example by IIS. If it is, choose another default.
3. **Deep link formats:**
   - a Dagster asset and a run;
   - a Marquez dataset;
   - a Superset dashboard by slug;
   - a MinIO table path;
   - a Nessie branch.

   Each one must be stable on the pinned versions.
4. **Latency.** The home page calls several services. Measure it with the stack under a pipeline run, and decide whether health and run summaries need a short cache.
5. **Licenses.** Verify against the projects' own license files. Expected: Caddy, Apache 2.0; FastAPI, MIT; htmx, BSD.

### Alternatives Considered

- **A dashboard launcher (Homepage, Homarr, Heimdall).** Configuration only, with tiles and service status. It solves remembering ports and nothing else: there is no catalog and no navigation between tools by data asset.
- **A shell with every tool in iframes.** It looks closest to a commercial workspace. Several of these applications refuse to be framed, logins inside frames break on cookie rules, and each tool's own navigation fights the shell. It would be fragile to keep working across upgrades.
- **Backstage.** A developer portal with a software catalog and plugins. It is a Node application with its own database and catalog format. It would duplicate the contract, and it is built for software ownership, not data assets.
- **OpenMetadata or DataHub.** Data catalogs with lineage, quality, and search, close to what the catalog pages do. They need their own stores (Elasticsearch, a database, Kafka for DataHub), ingest metadata into a second copy, and bring their own model of ownership and quality. NovaLake's contract, framework, and MCP tools are already the source of truth. Revisit if the catalog outgrows the console.
- **A single-page application (React and TypeScript).** Richer interactions, but a second language, a Node build, and a second test toolchain in CI. Server-rendered pages keep the console in Python, testable with the same pytest suite, and calling the read tier in process. Revisit if the pages need client-side state that htmx cannot handle well, such as an interactive lineage graph.
- **Streamlit.** Fast to build and in Python, but it is made for single data apps, not a multi-page product with stable URLs and its own design.
- **Paths instead of subdomains on the gateway.** One host name is simpler. But Superset, MinIO console, Marquez web, and the Spark UIs would need path prefix support or rewriting, and some do not support it.

### Consequences

- Positive:
  - One address for the whole platform. Every interface has a name instead of a port.
  - People get what agents already have: one place to answer the questions that span the services. Because it is the same read tier, both see the same facts.
  - The console adds no state and no copy of metadata: it reads the contract, Dagster, Marquez, Nessie, DuckDB, Kafka Connect, and Cube live.
  - Navigation by data asset, with deep links into the tool that owns each detail.
- Negative:
  - Two new services (the gateway and the console) and a web application to maintain: templates, styles, and deep links that can break when a tool is upgraded.
  - The console's pages are only as fast as the slowest service they call.
  - Direct ports and gateway names coexist, so there are two ways to reach each tool.

### Addendum: Spike Results (Module 11, Phase 0)

Date: 2026-12-06. The spike ran a throwaway gateway on the running stack: `caddy:2` (Caddy 2.11.9) on the Compose network, published on `127.0.0.1:80`, with one route per subdomain. The browser was Chromium (the Claude desktop app's built-in browser). Nothing was committed except this addendum.

1. **Every interface works on its subdomain, with no change except Spark.**

   | Interface | Route | Checked | Result |
   | --- | --- | --- | --- |
   | Dagster | `dagster.` -> `dagster-webserver:3000` | asset catalog, a run, an asset's checks, GraphQL, the live-update websocket (`graphql-ws` returns `connection_ack`) | works |
   | Marquez web | `lineage.` -> `marquez-web:3001` | dashboard, dataset and job lineage graphs; its API calls go through its own server, on the same name | works |
   | Superset | `bi.` -> `superset:8088` | login, redirects (they keep the host), a dashboard by slug with every chart loading from Cube | works |
   | MinIO console | `storage.` -> `minio:9001` | login, object browser down to a table's folder | works |
   | Nessie | `catalog.` -> `nessie:19120` | tree, a table, commit history | works |
   | JupyterLab | `lab.` -> `notebook-lab:8888` | the lab UI; a temporary kernel answered `kernel_info_request` over its websocket, then was deleted | works |
   | Spark master | `spark.` -> `spark-master:8080` | the master UI | works; the worker link does not (below) |

   - **Spark.** The master UI links each worker by its container IP (`http://172.19.0.11:8081`), which the host cannot reach. Spark's reverse proxy fixes it: with `spark.ui.reverseProxy=true` and `spark.ui.reverseProxyUrl=http://spark.novalake.localhost` (in `SPARK_MASTER_OPTS` and `SPARK_WORKER_OPTS`), the master serves each worker at `/proxy/<worker id>`, and the worker page loads through the gateway. So the worker needs no route of its own. The spike set the options with a temporary Compose override, then restored the services.
   - Superset logs a failed service worker registration (`/static/service-worker.js`). It returns 404 on the direct port too, so this is Superset's, not the gateway's.
   - No interface needs a path prefix, a rewrite, or a header change.
2. **The gateway port: 80 is free on this Windows host.** Nothing listens on 80, and HTTP.sys has no URL reservation for it. Port 80 stays the default (`NOVALAKE_GATEWAY_PORT`). A host where 80 is taken sets another port, and the console's names then carry it (`http://novalake.localhost:8000`).
3. **Deep link formats**, confirmed on the pinned versions:

   | Target | URL | Note |
   | --- | --- | --- |
   | Dagster asset | `dagster./assets/<layer>/<table>` (`?view=checks`, `?view=lineage`, `?view=events`) | the asset key is the table identifier without `novalake.` |
   | Dagster run | `dagster./runs/<run id>` | |
   | Marquez dataset lineage | `lineage./lineage/dataset/novalake/<layer>.<table>` | the namespace is required: the dataset list opens on `default` |
   | Marquez job lineage | `lineage./lineage/job/novalake/<job name>` | job names are `novalake_pipeline.<step>` |
   | Superset dashboard | `bi./superset/dashboard/<slug>/` | slugs `novalake-sales`, `novalake-products`, `novalake-operations` |
   | MinIO table folder | `storage./browser/<bucket>/<url-encoded prefix>` | the folder has a UUID suffix (`gold/daily_revenue_<uuid>/`), so the console reads it from the table's metadata location in the catalog |
   | Nessie | `catalog./tree/<branch>/<namespace>`, `catalog./content/<branch>/<namespace>/<table>`, `catalog./commits/<branch>/` | works for any branch name |
   | Spark worker | `spark./proxy/<worker id>` | with the reverse proxy on |

4. **Latency: small, with no cache needed.** The spike timed the read-tier calls of the home and asset pages from the `mcp` container (same image and network as the console), each three times. The table shows medians in seconds, idle, and the range over three moments of a pipeline run (the Dagster webserver at 230% to 670% CPU). The worst single sample was 0.84 s, for `run_quality_check`.

   | Call | Page | Idle | During a run |
   | --- | --- | --- | --- |
   | health of 8 services (parallel) | home | 0.014 | 0.025-0.042 |
   | `list_runs(10)` | home | 0.006 | 0.012-0.014 |
   | `get_run_status` | home | 0.086 | 0.058-0.098 |
   | `get_ingestion_status` | home | 0.188 | 0.221-0.270 |
   | `list_datasets`, `describe_dataset` | catalog, asset | < 0.001 | < 0.001 |
   | `get_asset_checks` | asset | 0.088 | 0.091-0.278 |
   | `get_lineage` | asset | 0.070 | 0.087-0.148 |
   | `run_quality_check` | asset | 0.318 | 0.655-0.766 |
   | `query` (10-row sample) | asset | 0.079 | 0.184-0.208 |
   | `list_branches` | branches | 0.003 | 0.008-0.018 |
   | `list_metrics` | metrics | 0.008 | 0.012-0.022 |
   | `query_metric(orders.revenue)` | metrics | 0.012 | 0.026-0.033 |

   A page that calls its tools in parallel loads in under a second even during a run. Panels still load separately (htmx), so one slow or down service only delays its own panel. `run_quality_check` is the slowest call (it reads the table with DuckDB): the asset page loads it last.
5. **Licenses**, from the projects' own license files:
   - Caddy: Apache 2.0.
   - Starlette: BSD-3-Clause. Jinja2: BSD-3-Clause. httpx (tests only): BSD-3-Clause.
   - htmx: Zero-Clause BSD. Two lines are maintained (2.0.x and 4.0.x); phase 1 pins one and vendors it.
   - FastAPI: MIT. Not adopted (below).
6. **Footprint.** The gateway uses 18 MiB idle, and its image is 92 MB.

Changes to the decision:
- **Starlette instead of FastAPI.** Starlette, uvicorn, and Jinja2 are already in the platform image and in the host's dev requirements (through `mcp` and `dagster`). FastAPI is not. Its additions are request validation and OpenAPI, which matter for a JSON API, not for server-rendered pages. The console uses Starlette directly, and FastAPI is not added. Tests use Starlette's test client, which needs `httpx` in the dev requirements and the image.
- **Spark's reverse proxy is on** (`spark.ui.reverseProxy`), and the gateway has no route for the worker.
- **The gateway image is pinned** (`caddy:2.11.9`), like every other service.

### Amendment: The Platform Wiki (Module 11, Phase 7)

Date: 2026-12-09. Status: Accepted. A new console page and new read tools (L2 in `governance/framework.yaml`), so an amendment, not a new ADR.

Context: people asked where to learn how each tool is used here and which practices to follow. The answers were spread across `CLAUDE.md`, the ADRs, the module documents, and memory of past problems, and a separate wiki (Azure DevOps, Confluence, a docs site) would drift from the repository it describes.

Decision:

- **The console shows the repository's documentation as a wiki** (`/wiki`): `README.md` and `docs/`, a page tree ordered by folders and `.order` files (otherwise by title, numbers by value), rendered pages with a table of contents, search, and links to edit a page and to its history. Nothing is copied: each page is read from the chosen environment's tree when it is asked for, so `main` shows production's documentation and a feature shows its own.
- **Agents read the same pages** through three read tools: `list_docs`, `read_doc`, and `search_docs` (`platform_mcp/docs.py`). The console reads them only through these tools, as every other page.
- **Rendering:** `markdown-it-py` (MIT, pinned 4.0.0; already in the image as a dependency of `rich`), CommonMark with tables. Raw HTML in a page is escaped, links between pages, images, and repository paths in code spans are rewritten, and images are served with `Content-Security-Policy: sandbox`.
- **One guide per tool** in `docs/tools/`, with six fixed sections. Each good practice links to the rule it summarizes; the rule stays where it is enforced. The guides of the services the console checks show the service's health.
- **Tests keep it from drifting:** every component of `docs/evolution.md` and every gateway route has a guide, every guide has the six sections, and every link, heading link, and repository path in `docs/` resolves. A change to a tool updates its guide (the `documentation` item and the `new_technology` change type of the framework).

Alternatives: a static site (MkDocs) beside the console, which is a second server and a build step, and its search would not reach agents; a wiki outside the repository, which drifts; GitHub's view of the files, which has no tree across folders, no environment, and no tool health.

Consequences: the documentation is versioned and promoted with the code it describes, and is read by people and agents from the same files. A page changes on an environment only after its promotion and that environment's next run, which moves its worktree. Pages use GitHub's Markdown without raw HTML.

## ADR-024: Environments, Feature Branches, and Actions from the Console

- Status: Accepted (2026-12-07, after the spike of Module 11 phase 6; see "Addendum: Spike Results (Module 11, Phase 6.0)"). Implemented in phases 6.1 to 6.5 (completed 2026-12-08); see the implementation notes below and `docs/architecture/module_11_platform_console.md`
- Date: 2026-12-07
- Amends ADR-013 (write-audit-publish publishes into an environment, not only into `main`), ADR-020 (worktree code may publish into its own feature branch), and ADR-023 (the console gets a closed set of actions).

### Context

After Module 11 the platform has one environment. Every run forks `run-<id>` from `main`, and the `catalog/main` asset merges it into `main` when every blocking check passed. Everything else reads `main`:

- Cube and Superset, by construction (`semantic/cube.js` attaches the catalog root, so DuckDB reads the default branch);
- the console, the governed measures (`query_metric`), and Marquez, whose namespace has no branch;
- the code: Dagster loads `orchestration.definitions` from the project checkout mounted at `/opt/novalake`, whatever branch it is on.

Two kinds of branch already exist, but nothing pairs them:

| Branch | Versions | Today |
| --- | --- | --- |
| Git | code: jobs, contract, cubes, dashboards, checks, framework | `main`, feature branches on the host, agent worktrees `agent/<id>` (ADR-020) |
| Nessie | data: the state of every Iceberg table at once | `main`, and `run-*` branches that live one run (or until diagnosed) |

So a change can be tested only in two ways: against `main` data through an evaluation run that never publishes (agents), or by publishing it. There is no place where a change lives for days, accumulates its own data, and is reviewed before it reaches the data people use. Commercial platforms solve this with environments and deployment pipelines: Microsoft Fabric with Git integration and deployment pipelines (dev, test, prod), Databricks with Git folders and asset bundles per target, Snowflake with zero-copy clones per environment.

The console (ADR-023) is read-only. It shows a failed check and links to the tool that owns it, but a person still leaves it to create a branch, run the pipeline, or open a pull request. The user's direction for phase 6 is a platform where people work end to end: choose an environment, create a feature, run it, and promote it, from one place, with confirmation.

How each component relates to a branch today, and what an environment needs from it:

| Component | Today | With environments |
| --- | --- | --- |
| Postgres `ops`, Debezium, Kafka | no branches: the one operational source | nothing changes: CDC offsets and the Silver watermark are table properties on the Nessie branch (ADR-019), so each environment consumes the same topics with its own offsets |
| Nessie | `main` and `run-*` | long-lived `dev` and `uat`, and feature branches |
| MinIO | files; Nessie branches share the files they did not rewrite | nothing changes |
| Spark jobs | read and write `NOVALAKE_CATALOG_REF` | nothing changes |
| Dagster | no notion of a branch; runs publish into `main`; the asset view shows the latest materialization from any run | runs name a target environment; publish merges into that environment; the code a run executes comes from that environment's git branch |
| Marquez | one namespace, `novalake` | one namespace per environment |
| DuckDB, MCP read tools | take a `ref`, except `query_metric` | the environment is a `ref` |
| Cube, Superset | `main` only | Cube per environment (preview outside `main`); Superset stays on `main` |
| Console | reads `main`, and repository files from the checkout | a global environment selector, and actions |
| CI | runs on pull requests and on pushes to `main` | runs on pull requests into `dev`, `uat`, and `main` |

### Decision

Introduce **environments**: named pairs of a git branch (code) and a Nessie branch (data), with promotion between them. Give the console a closed set of **actions**, each confirmed by the person and executed as a recorded Dagster run.

- **Environments.**
  - Three long-lived environments: `dev`, `uat`, and `main` (production). `main` keeps its name: every reader, document, and rule that says `main` stays true.
  - An environment is defined as data, in `governance/environments.yaml`: its name, git branch, Nessie branch, which environment it is promoted from, whether it has a schedule, and the lineage namespace. `core/config.py` loads it. The definition also names the repository (this one), so a second repository can be added later without a new model (see "Not in scope").
  - `dev` and `uat` are forked from `main` once (zero-copy in Nessie) and then live on their own.
  - **Each environment owns its data.** Its data is written only by its own runs, from the same sources, with its own CDC offsets. Write-audit-publish stays as it is, inside the environment: a run forks `run-<id>` from the environment's Nessie branch, runs the environment's code, and the publish asset merges into that environment only if every blocking check passed.
  - Only `main` has the daily schedule. `dev` and `uat` run on demand.
- **Feature branches.**
  - A feature is created from an environment (usually `dev`): a git branch `feature/<name>` in a platform-managed worktree, and a Nessie branch for its data, forked from the environment's.
  - A feature runs its own code on its own data. It never merges data into an environment. When it is done, its code goes to the environment through a pull request; its worktree and Nessie branch are then deleted.
  - Agent workspaces (ADR-020) become features owned by an agent. Their rule is relaxed, not removed: worktree code may publish into its own feature branch, and never into `dev`, `uat`, or `main`.
- **Promotion moves code, not data.**
  - `dev` to `uat`, and `uat` to `main`, by a git pull request between the environments' branches. The pull request is the record of the change and keeps CI, `check_contract.py`, and human review.
  - After the merge, the target environment runs the pipeline with the promoted code, and publishes only if every blocking check and the semantic reconciliation pass. Production data is produced only by code that reached `main`.
  - A promotion can be opened only when the source environment's latest run, at the commit being promoted, passed.
  - Nobody merges into `main` by hand, and no action merges a git branch: merging stays a human act on the pull request.
- **Every component follows the environment.**
  - Dagster: runs carry the tag `novalake/env`. The publish asset merges into the run's environment. The code a run executes comes from the environment's worktree, through the mechanism agent workspaces already use (`code_root_for`). The console filters runs and checks by environment.
  - Marquez: one lineage namespace per environment (`novalake` for `main`, `novalake-dev`, `novalake-uat`, `novalake-<feature>`), from `NOVALAKE_LINEAGE_NAMESPACE`.
  - MCP read tools: every tool that reads data takes the environment as its `ref`. `query_metric` takes it too, and labels answers outside `main` as previews. Business numbers that agents report still come from `main` only.
  - Cube: one data source per environment, selected by the request's security context. Superset stays on `main`.
- **Console actions: an `operate` tier.**
  - A closed list, each with a confirmation page that says exactly what will change:
    1. create a feature from an environment;
    2. run the pipeline in an environment or a feature;
    3. open a promotion pull request (`feature` to `dev`, `dev` to `uat`, `uat` to `main`);
    4. delete a feature (worktree, git branch once merged, Nessie branch);
    5. delete a `run-*` branch whose failure was diagnosed;
    6. resume the CDC connector.
  - Each action runs as a Dagster job (`novalake_ops`), with the person's request as its config. Dagster's run history is the audit log: who asked, what, when, and the result. The console never changes state in its own process.
  - The operate tier lives in `platform_console/operate.py`, separate from `ReadTier`. Pages still read only through `ReadTier`.
  - The MCP server keeps only read tools. Agents get no operate tier: their changes stay in workspaces (ADR-020).
- **Development from the console.**
  - "Edit" links open the file that owns a detail (a job, the contract, a cube, a check) in the person's editor, at the line, in the worktree of the selected environment or feature. The files that change together come from `governance/framework.yaml`. Links use `vscode://`, so the editor stays the person's own; an editor served behind the gateway (code-server) is not part of this decision.
  - A SQL page runs one read-only `SELECT` through the `query` read tool, on the selected environment.
- **Framework (ADR-021).**
  - New item type `environments` (`governance/environments.yaml`): L4. Adding, removing, or changing an environment is a change of the platform's architecture.
  - New change type `new_console_action`: L4. A new action changes what people can do to the platform.
  - Promotion into `main` is L3 at least: it changes the published data. The pull request into `main` carries the level of its highest change, as today.
- **Not in scope:**
  - A second repository. The environment definition names the repository, so it can be added later, for example to separate data products from the platform.
  - Promoting data between environments (Nessie merges between `dev`, `uat`, and `main`).
  - Authentication and roles. Actions are confirmed but not authorized: the platform stays local and single-user. Remote use needs authentication first.
  - Dashboards per environment in Superset.
  - An editor inside the console.

### Open Questions (the spike settles them before acceptance)

1. **Cube on a branch.** `semantic/cube.js` attaches the catalog root because DuckDB 1.5 appends the prefix from Nessie's config and reads only the default branch, while `core/duck.py` attaches `<catalog>/<ref>`. Can Cube's DuckDB read `dev` and `uat`? Can one Cube instance serve several environments (`driverFactory` and `contextToAppId`), or does each environment need its own instance?
2. **Branch names.** Nessie allows `feature/x`, but the Iceberg REST prefix is part of a URL path. Do Spark, DuckDB, and Cube read a Nessie branch with a slash? If not, Nessie branches are `feature-<name>` while git keeps `feature/<name>`.
3. **Dagster per environment.** Run tags only, or asset partitions per environment, so the asset view shows each environment's state? Do asset checks support partitions in Dagster 1.13? And how does a feature's code add an asset that the loaded definitions do not have?
4. **Where worktrees live, and who writes them.** Agent workspaces are created on the host and mounted read-only (ADR-020), and the Dagster images have no git. Environment and feature worktrees need git in a container with a writable directory, or a small service on the host. Editor links need the host path of each worktree.
5. **Pull requests from the platform.** Opening a pull request needs the GitHub CLI and a token in the container that runs actions, or a host service. Without a remote, does the action show the command instead?
6. **Storage.** Three environments that rebuild their tables: measure the MinIO footprint and decide whether Nessie and Iceberg garbage collection is needed.
7. **CDC for an environment that rarely runs.** Compacted topics keep the latest record per key, but tombstones expire. Can an environment that has not run for weeks lose deletes? Decide its retention rule or a full reload.

### Alternatives Considered

- **Promote data with Nessie merges (`dev` into `uat` into `main`).** Cheap and exact, but `main` changes every day from CDC, so merges from a branch that forked days ago conflict on the same tables. Production data would also come from runs of code that never reached `main`.
- **One stack per environment** (three Docker Compose projects, or separate catalogs and buckets). Full isolation, but three times the services on one machine, and no zero-copy fork of the data.
- **Namespaces per environment** (`novalake.dev_silver`, as dbt targets do). Changes the published namespaces (`bronze|silver|gold`), copies the data, and loses atomic, multi-table commits per environment.
- **lakeFS.** Git-like branches over object storage. NovaLake already has them at the catalog level with Nessie.
- **Dagster+ branch deployments.** Environments per pull request, but a hosted, paid product.
- **Actions executed by the console process.** Simpler, but with no record. Dagster runs give the audit log, retries, and logs for free.
- **Rename `main` to `prod`.** Clearer for some people, but it changes every reader, rule, and document that says `main`, and Nessie's default branch.
- **An editor in the console** (code-server or Monaco). One more service to secure and maintain, and it duplicates the person's own editor.

### Consequences

- Positive:
  - A change lives in its own environment or feature, with its own data, for as long as it needs, before it reaches production. That is the development practice the platform was missing.
  - Production data is produced only by code that went through pull requests into `main`, with CI, contract checks, and review.
  - People work end to end in one place: choose an environment, create a feature, run it, see its checks and data, and open its promotion, with confirmation and a record in Dagster.
  - Agent workspaces and human features become one concept.
- Negative:
  - Several copies of the data: each environment rebuilds its own. Storage grows, and garbage collection may be needed.
  - Every component must follow the environment (Dagster, Marquez, Cube, the MCP tools, the console). A component that keeps reading `main` shows wrong facts for an environment.
  - The console stops being read-only by construction: its actions are a new attack surface, acceptable only while the platform is local and single-user.
  - More moving parts per change: a feature, a pull request, a run per environment.

### Addendum: Spike Results (Module 11, Phase 6.0)

Date: 2026-12-07. The spike ran on the running stack with throwaway Nessie branches (`spike/slash`, `spike-dash`), a throwaway Dagster code location on the host, and a temporary Postgres port forwarder. Every temporary change was reverted and every spike branch deleted. Nothing was committed except this addendum.

1. **Cube on a branch: it works, but only with DuckDB 2.0.**
   - Cube `v1.8.37`, the latest release, bundles `@duckdb/node-api` 1.5.6. Attached at `<catalog>/<ref>`, it fails for every ref, `main` included, with an empty `Invalid Configuration Error`. Attached at the catalog root, it reads the default branch only: Nessie's `/v1/config` returns the prefix `main|novalake`, and `?warehouse=<ref>|novalake` is rejected as an unknown warehouse.
   - `@duckdb/node-api` 2.0.1 reads `main`, `spike-dash`, and `spike%2Fslash` from the same `ATTACH`. Cube's own driver (`@cubejs-backend/duckdb-driver` 1.8.37) runs unchanged on it: `driver.query` returned the same revenue on `main` and on the branch, and saw the table that only the branch had.
   - Every 1.8.x release of the driver pins 1.5.6, so no Cube release brings DuckDB 2.0 yet.
2. **Branch names with a slash: they work, URL-encoded.**
   - Nessie accepts `spike/slash`. In the Iceberg REST prefix a raw slash returns 404, and `|` returns 400; `spike%2Fslash` works.
   - Spark 3.5 created a table and read it on `spike%2Fslash` and on `spike-dash`. Nessie's diff showed the table only on those branches, and DuckDB on `main` did not see it.
   - DuckDB 2.0.1 (the platform image) reads `spike%2Fslash`.
3. **Dagster per environment: dynamic partitions.**
   - Dagster 1.13.31 accepts `partitions_def` on `AssetCheckSpec` and `@asset_check`. In an in-memory test, a `multi_asset` with a `DynamicPartitionsDefinition` and a partitioned check kept the materialization and the check result of each environment apart (`dev` failed its check while `main` passed). A partition added at run time (`feature/x`) ran like the others.
   - The platform's code location loads from the project checkout, whatever branch the person has checked out. During the spike Dagster was serving `feature/adr-024-spike`.
   - The run queue allows one run at a time, so an action would wait behind a pipeline run.
4. **Worktrees and git: a code location on the host.**
   - The Dagster images have no git, and agent workspaces are created on the host and mounted read-only (ADR-020). The host has git and the GitHub CLI, signed in.
   - A Dagster code location served from the host (`dagster api grpc`, port 4266) and registered as a `grpc_server` at `host.docker.internal:4266` loaded in the webserver. A run launched through GraphQL from a container ran on the host: it created a worktree on a new branch, listed it, removed it and its branch, and found `gh` signed in. Dagster recorded the run and its logs.
   - The run on the host writes to Dagster's storage with the instance configuration of the daemon. Postgres's host and port must therefore come from environment variables: `postgres:5432` inside Docker, and the published port on the host.
   - On this host, port 5432 also belongs to a native Windows PostgreSQL, which answers on IPv4 and on `::1`. Host processes reached NovaLake's Postgres only through another port (a temporary forwarder on 55432).
   - The host needed `dagster-postgres`, installed from wheels downloaded in a container, because pip downloads fail on this host.
5. **Pull requests: from the host.** With the code location on the host, `git push` and `gh pr create` use the person's own credentials. No token goes into a container.
6. **Storage: environments are cheap; history is not.**
   - The current data of `main` takes 4.0 MiB in 31 tables: Bronze 1.4, Silver 1.2, model 1.2, Gold 0.2, and quarantine 0.
   - MinIO holds 224 MiB, almost all of it snapshot history from earlier runs and kept branches.
   - Two more environments add about 8 MiB of current data, plus the history of their own runs. Expiring snapshots is maintenance the platform needs anyway; environments do not change it.
7. **CDC deletes: a real risk.**
   - The six `novalake.ops.*` topics are compacted, with `delete.retention.ms` of 24 hours, `segment.ms` of 7 days, and `min.compaction.lag.ms` of 0.
   - After compaction, only a deleted key's tombstone is left, and it is removed 24 hours later. An environment whose offsets are older than that never sees the delete, and keeps the row. With these settings, that can happen about eight days after the delete.

Changes to the decision:
- **Nessie branch names match the git names** (`feature/x`). `core.config.catalog_uri` URL-encodes the ref, and `semantic/cube.js` builds its endpoint the same way. That is the only place a ref becomes a path.
- **Cube reads environments with DuckDB 2.0.** The thin image (`infra/cube/Dockerfile`) overrides `@duckdb/node-api` with a pinned 2.0.x. One Cube instance serves every environment: the ref comes from the request's security context, and `contextToAppId` keeps a cache per environment. Phase 6.1 validates it end to end, reconciliation included. If it fails, the fallback is one Cube instance per long-lived environment.
- **Environments are Dagster dynamic partitions** (`novalake_env`) on every asset and check. A run's partition key is its environment, and the tag `novalake/env` stays for filters. An asset that only an environment's or a feature's code defines is not in Dagster's graph until it reaches the code location's checkout. Its job still writes it, and the console shows it from Nessie.
- **The platform's code location loads from a `main` worktree**, not from the person's working copy.
- **Concurrency by tag:** pipeline runs (`novalake/kind=pipeline`) run one at a time, and action runs (`novalake/kind=ops`) do not wait behind them.
- **Actions run in a code location on the host** (`novalake_ops`), which owns git, worktrees, pushes, and pull requests.
  - It is started like the branch-write server, with `python -m platform_ops.server`. When it is not running, its location shows as unavailable, and each action says how to start it.
  - Environment and feature worktrees live outside the project, like agent workspaces. Dagster mounts them read-only as code roots.
  - It runs no Spark and no data jobs, so it is not an image and the Python version rule does not apply. The branch-write server on the host follows the same rule.
- **Postgres is reachable from the host on a configurable port:**
  - Dagster's instance configuration reads Postgres's host and port from environment variables (`NOVALAKE_DAGSTER_PG_HOST`, `NOVALAKE_DAGSTER_PG_PORT`);
  - Postgres's published port comes from `NOVALAKE_POSTGRES_HOST_PORT` (default 5432), so a host whose port 5432 is taken uses another;
  - `dagster-postgres` joins the host requirements.
- **CDC deletes are protected:**
  - `cdc-setup` sets `delete.retention.ms` on the `ops` topics (default 30 days, `NOVALAKE_CDC_DELETE_RETENTION`);
  - a blocking check stops an incremental Bronze load when the environment's offsets are older than that retention. That environment needs a full reload of Bronze, and phase 6.1 chooses the mechanism (a Debezium ad hoc snapshot is the first candidate).
- **Storage:** no change for environments. Snapshot expiration is a separate maintenance item.

### Addendum: Phase 6.1 Implementation Notes

Date: 2026-12-07. Where phase 6.1 settled what the decision left open, or departed from it:

- **The full Bronze reload is a rebuild from the compacted topic, not a blocking check.** Bronze records when it last read its topic (`novalake.cdc.loaded_at`). A load older than the delete retention (`NOVALAKE_CDC_DELETE_RETENTION_DAYS`, default 30) rebuilds Bronze from the start of the topic, which compaction keeps as the latest event of every live key, and records `novalake.cdc.rebuilt_at`. Silver rebuilds in full when its Bronze, or an ancestor's, was rebuilt after its watermark, because an incremental Silver never sees the keys a rebuild dropped. No run stops, and no Debezium snapshot is needed.
- **The partition tag is Dagster's own** (`dagster/partition`), so the run filter `novalake/env` was not added. Runs from before environments have no partition and count as production's.
- **Cube needs `contextToOrchestratorId` too.** Cube keeps one driver per orchestrator id; with `contextToAppId` alone every environment read through the first driver created, `main`'s.
- **The publish asset is `catalog/publish`.** Its step was `catalog__main`; the console reads both.
- **Environment branches cannot be deleted** through `core.catalog` (only `main` was protected before); features can.
- **Deferred to phase 6.2:** the platform's code location loading from a `main` worktree. Phase 6.1 loads it from the project checkout, while each run executes its environment's worktree.

### Addendum: Phase 6.2 Implementation Notes

Date: 2026-12-07. Actions and features:

- **The actions are data.** `core/actions.py` holds the closed list, the parameters, their validation, and the sentences of each confirmation page. The console shows them; the `novalake_ops` run validates the same request again and logs what the page promised before doing it. Its outcome is written as run tags (`novalake/result`, `novalake/link` for a pull request, `novalake/launched_run`), so the result page reads it through the read tier like any run.
- **`novalake_ops` is served from the host** by `python -m platform_ops.server` (127.0.0.1:4266; Docker Desktop reaches it as `host.docker.internal`, and Compose maps that name to the host gateway on Linux, where `NOVALAKE_OPS_BIND` may need another address). Its Dagster home (`.dagster_ops`) is a copy of `orchestration/dagster.yaml`, with Postgres at `127.0.0.1:NOVALAKE_POSTGRES_HOST_PORT`. Action runs carry `novalake/kind=ops` and never wait behind a pipeline run.
- **Running the pipeline is an action** that launches the pipeline run: it first moves an environment's worktree to its remote branch (a feature's worktree runs as it is), then launches `novalake_pipeline` for the partition with the commit it runs (`novalake/commit`, and `novalake/uncommitted_changes`). A promotion is opened only when the source's latest pipeline run succeeded at the commit being promoted, without uncommitted changes. Scheduled and scripted runs record no commit, so a promotion needs a run launched from the console.
- **Promotion pushes only a feature's branch** and opens the pull request with `gh pr create` (or shows the one already open). Deleting a feature needs its Nessie branch (people name their own git branches `feature/<x>` too, and those are never touched), refuses uncommitted changes, retries a worktree Windows keeps locked for a moment, deletes its Nessie branch and partition, and deletes its git branch only when it is merged into the remote branch of `dev`.
- **The platform's code location loads `main`'s worktree** through `infra/dagster/code_location.py` (a `python_file` location that keeps the name `orchestration.definitions`, so run history stays attached). It falls back to the project checkout while the worktree does not exist. A console run of `main` that moves the worktree reloads the location.
- **Evaluation runs without an agent workspace execute the project checkout** (`NOVALAKE_CHECKOUT`): they evaluate the platform being developed, and their fault copies live in its `evals/.work`. Since phase 6.1 they would have executed `main`'s worktree, which has no `evals/.work`.
- **The console posts actions from its own pages only** (the `Origin` header must be the console's). Actions are confirmed, not authorized: the platform stays local and single-user.
- **Agent workspaces appear as features owned by an agent** from their validation runs (`novalake/workspace`): the read tier runs in a container without git.
- Action runs belong to no environment: the read tools report them as `platform`, and the runs page lists them unfiltered.

### Addendum: Phase 6.3 Implementation Notes

Date: 2026-12-07. Development from the console:

- **A read tool says where a detail is defined.** `locate_source(target, env)` (`platform_mcp/sources.py`) answers for a table (`gold.daily_revenue`), one of its checks (`gold.daily_revenue#not_empty`), or a measure (`orders.revenue`) with files and lines: the job's function (`transform_<entity>`, `quality_rules` for quarantine, `build_<name>`), the entry in the contract, the pinned definition, and the registry; the registry entry of a check, or the `core/quality.py` helper that builds it from the contract; the cube entry of a measure and its reconciliation. Plain text search, no import, so a feature's files are located even when they do not import. It adds the change policy of the first file (its level and what changes together), so agents and the console read the same answer.
- **Edits happen where code is written.** In a feature, the files are its worktree's (it has its own git branch). In `main`, `uat`, or `dev` they are the project checkout's: environment worktrees follow their branch at a detached commit and `sync` refuses local changes, so a change reaches an environment through a feature or a branch and a promotion pull request, and the panel says so.
- **Editor links are `vscode://file/<host path>:<line>`** (`links.editor`). The console runs in a container, so `run_job up` passes the host paths of the checkout and of the environments directory (`NOVALAKE_HOST_PROJECT_DIR`, `NOVALAKE_HOST_ENVIRONMENTS_DIR`; `.env` can set them). Without them the files and lines still show, without links. The MCP and console containers mount the environments directory read-only (`/opt/novalake-envs`).
- **Pages link to their source:** a "Change this table" panel on each data asset page, "Change this measure" on each measure page, and "Change this check" on every check, which opens `/source?target=<table>#<check>`.
- **The SQL page** (`/sql`) runs one read-only `SELECT` through the `query` read tool on the chosen environment's Nessie branch, at most 200 rows. A query the guard or DuckDB refuses says why; a service that does not answer says which. The data asset pages link to it with the table's query.

### Addendum: Phase 6.4 Implementation Notes

Date: 2026-12-07. Visual pass:

- **History comes from read tools first.** `get_table_history(table, env)` reads a table's materializations from Dagster, keeps the environment's pipeline runs (runs from before environments count as `main`), and marks those that published (the run also materialized `catalog/publish`, or `catalog/main` before environments), with the contract's freshness. `get_run_status` adds each step's start and end (`step_timings`), and `get_lineage` adds the direct neighbors, one job away (`direct`).
- **Charts are server-rendered data** (`platform_console/charts.py`, drawn by `platform_console/templates/_charts.html`): positions are percentages of the plot, so text never scales with the chart and every chart fits a phone. No chart library and no JavaScript framework: lines are one SVG with non-scaling strokes, bars and dots are elements. Every chart has its table view, and hover and keyboard focus show each target's value (`platform_console/static/js/console.js`, text only).
- **What is charted:** a table's rows at each run (hollow dots for runs that did not publish) and the hours between its publishes against the contract's freshness thresholds, on each data asset page; run durations on the runs page; a run's steps as a timeline by layer; a measure by period on its page, one line per group up to eight. A one-step lineage graph replaces the lists on the data asset page.
- **Color follows the job, and is validated.** One series takes the accent; groups take eight categorical slots in fixed order, checked for color vision deficiencies against the light and dark surfaces (the dataviz method's validator); steps take their layer's color; thresholds take the state colors and always carry their words.
- **Pages update while a run runs:** the runs page and a running run's page ask for themselves every 5 seconds (htmx `every 5s` with `hx-select`), and stop once nothing runs.
- **A command palette** (Ctrl+K, or the button in the top bar) finds pages, tables, and measures, and **a dark theme** gives every color token its own step; the toggle wins over the system setting and is remembered in the browser.

## ADR-025: Reliable Operations: Health by the Contract, a Self-Starting Platform, and a Feed That Survives Restores

- Status: Accepted (2026-12-21, after the spike of Module 12; see "Addendum: Spike Results (Module 12, Phase 12.0)")
- Date: 2026-12-21
- Amends ADR-019 (the connector sends a heartbeat; Bronze stores the identity of the topic it read) and ADR-024 (the schedule of `main` runs by default).

### Context

Modules 1 to 11 made each run trustworthy. Nothing kept the platform trustworthy between runs. A review on 2026-12-14 found:

- the home page said "main is up to date, published 4 days ago" while the contract fails freshness after 50 hours;
- the production schedule existed and was stopped, so nothing refreshed without a person;
- no service restarted with Docker, and the actions server is a process started by hand;
- the replication slot retained 375 MB of WAL with no event waiting, without a limit;
- there was no backup of the catalog, and the spike then showed that a restore can lose rows silently (below).

The plan is `docs/architecture/module_12_reliable_operations.md`.

### Decision

- **Health is one answer, judged by the contract.** A read tool, `get_environment_health(env)`, says whether an environment can be trusted now: the age of its last publish against the contract's freshness, its last run, its schedule, and the change feed. The home page, the alerts, and agents read it, so they cannot disagree. Only environments with a schedule can be stale.
- **The platform starts and refreshes on its own.** The schedule of `main` runs by default, declared in `governance/environments.yaml`. Long-running services restart with Docker (`restart: unless-stopped`). After a stop, Dagster launches one run for the missed refresh, not one per missed day.
- **The connector sends a heartbeat that the slot can confirm.** Every minute, Debezium runs `SELECT pg_logical_emit_message(true, 'novalake-heartbeat', '')` in `novalake_ops`. That is a logical decoding message: it creates no table, and `message.prefix.exclude.list` keeps it out of Kafka. Postgres keeps at most 2 GB of WAL for the slot (`max_slot_wal_keep_size`), and a `WARN` check reports when the slot retains more than half of it.
- **Bronze knows which topic its offsets belong to.** Next to its offsets, Bronze stores the Kafka topic id (`novalake.cdc.topic_ids`) and rebuilds from the start of the topic when the id differs. A table that has offsets but no stored id takes the current id without a rebuild, because it was loaded from that topic.

### Alternatives Considered

- **`lsn.flush.mode=connector_and_driver`**, the connector's documented mode for low-activity databases. Measured: the slot stays one transaction behind and never advances while `ops` is quiet.
- **A heartbeat interval without an action query.** Measured: it releases the WAL retained once, then stalls again.
- **A heartbeat table in `ops`.** It works, but it adds a table to the operational source and to the publication, outside the contract.
- **Resetting Bronze's offsets when restoring.** It depends on a person remembering it, and it does not cover a Kafka volume lost without a restore.
- **Prometheus and Grafana for health and alerts.** More services on one machine. The read tools, Dagster, and the console already hold the facts.

### Consequences

- Positive:
  - The platform says the truth about the age of its data, in one place.
  - WAL stays small while the source is quiet, and its growth is bounded and reported.
  - A restore, or a lost Kafka volume, rebuilds Bronze instead of skipping events.
- Negative:
  - The stack takes memory as soon as Docker starts. `run_job down` remains the way to free it.
  - Past the WAL limit Postgres drops the slot, and the connector takes a new snapshot. Bronze merges by key, so no rows are duplicated.
  - The heartbeat stops with the connector, so a stopped connector lets WAL grow again until the limit. The feed's alert covers it.

### Addendum: Spike Results (Module 12, Phase 12.0)

Measured on 2026-12-15 on the running stack, and in an isolated copy restored from a backup (a Docker network with no published ports).

| Question | Result |
| --- | --- |
| Does `lsn.flush.mode=connector_and_driver` release WAL? | No. The confirmed position moved from `0/1436B5E8` to `0/148F1D88` and stopped, 375 MB retained |
| A heartbeat interval alone? | The backlog was released once (368 MB to 54 kB), then the confirmed position stayed at `0/2BBD2A20` for four minutes |
| An interval with a logical message, excluded from Kafka? | Released, and the confirmed position kept advancing every half minute; retained WAL stayed between 13 and 63 kB with no new topic events |
| Are changes lost? | No. Changes made with Kafka stopped, and three kills of Kafka Connect during writes, left `ops` and Kafka identical for all six tables |
| Does the connector recover by itself when Kafka returns? | Not always. After one outage with pending changes its task stayed `UNASSIGNED` for more than 2 minutes; after a 90-second outage it recovered. A restart of Kafka Connect recovered it without loss |
| Does a missed refresh run once? | Yes, with default settings: in an isolated Dagster instance, a schedule that missed three times while the daemon was off launched one run at its start (`no partition set, so not trying to catch up`) |
| Can a backup be restored? | Yes. A dump of each Postgres database and a copy of the MinIO volume took 12 seconds with the stack running (250 MB). Restored in 31 seconds, all 31 tables had the same row counts and `gold.daily_revenue` the same total |
| Does Bronze survive new topics? | No. With new topics created from the restored `ops`, the orders job resumed at its stored offset 15,164 of 15,895 events: Bronze had 15,831 orders instead of 15,895, and every check passed. Without the stored offsets it rebuilt all 15,895 |
| Is the topic id available? | Yes: Kafka assigns one per topic, and `kafka-python` 3.0 returns it from `describe_topics` (`ef12c6b2-…` live, `e6bc0695-…` in the restored copy) |
