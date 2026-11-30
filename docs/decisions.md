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
  - Python 3.11 comes from the deadsnakes PPA because the official Spark 3.5.1 images ship 3.8 or 3.10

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
