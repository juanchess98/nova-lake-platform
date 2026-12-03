# NovaLake System Requirements

## Overview

This document defines the functional and nonfunctional requirements for the implemented NovaLake Module 1 baseline.

Module 1 scope is local-first and batch-oriented, with Spark + Iceberg medallion pipelines over deterministic synthetic commerce data.

## Functional Requirements

### FR-01 Data Generation

The platform must provide a reproducible synthetic commerce data generator that outputs six operational raw datasets:
- `customers`
- `products`
- `orders`
- `order_items`
- `payments`
- `shipments`

### FR-02 Raw Data Contract

The six datasets must be written as CSV files under `data/raw/` and documented in `metadata/datasets.yaml`.

### FR-03 Bronze Ingestion

The platform must ingest all six raw datasets into Iceberg Bronze tables (`novalake.bronze.*`) with ingestion metadata fields.

### FR-04 Silver Conformance

The platform must transform Bronze data into Silver tables (`novalake.silver.*`) with:
- standardized types and naming
- validation rules for statuses and monetary fields
- referential integrity across related entities

### FR-05 Gold Data Products

The platform must produce six Gold analytical datasets (`novalake.gold.*`):
- `daily_revenue`
- `sales_by_country`
- `top_products`
- `customer_revenue`
- `payment_success_rate`
- `shipment_delivery_summary`

### FR-06 Query and Exploration

Users must be able to query medallion layers via Spark SQL and explore outputs through the optional JupyterLab profile.

### FR-07 Environment Configuration Contract

Module 1 must require a project-root `.env` file (seeded from `.env.example`) for local credential/config loading in Docker Compose and operational scripts.

## Nonfunctional Requirements

### NFR-01 Reproducibility

Module 1 must be fully reproducible in a local containerized environment.

### NFR-02 Architectural Clarity

The platform must preserve explicit medallion layer boundaries and clear job responsibilities.

### NFR-03 Maintainability

Shared utilities must be reused for Spark/session/table behavior to reduce duplicated logic and improve consistency.

### NFR-04 Data Quality Baseline

Silver and Gold outputs must enforce core consistency checks (type integrity, arithmetic consistency, and entity references).

### NFR-05 Scope Discipline

Module 1 must remain intentionally simple and avoid introducing advanced infrastructure prematurely (for example MinIO, Kafka, Debezium, dbt).

### NFR-06 Evolution Readiness

Module 1 artifacts (docs, metadata contract, medallion naming, shared utilities) must support future module evolution without foundation redesign.

### NFR-07 Fail-Fast Configuration

Local operational scripts should fail fast when `.env` is missing to avoid ambiguous defaults and improve reproducibility.

## Module 3.5 Additions

### FR-08 Rejected Record Quarantine

Silver jobs must not drop invalid records silently. Records failing a quality or reference rule must be written to `novalake.quarantine.<entity>` with the failed rule names, the original Bronze record, and a rejection timestamp.

### FR-09 Persistent Catalog State

Nessie catalog state must persist across container restarts, consistent with the lifecycle of MinIO table data.

### NFR-08 Contract Consistency

Raw files, the operational Postgres schema, and pipeline jobs must match `metadata/datasets.yaml`, enforced by automated tests.

### NFR-09 Continuous Verification

Every push and pull request must run linting and the full test suite, including Spark transformation tests, in CI.

## Module 4 Additions

### FR-10 Asset-Based Orchestration

Every Bronze, Silver, quarantine, and Gold table must be an orchestrated asset with declared upstream dependencies, so the platform exposes a dependency graph and a run history per asset.

### FR-11 Table Checks

Every published table must be checked after it is written. A failed ERROR-severity check must stop downstream assets in orchestrated runs and fail direct CLI runs. Check results must be recorded with the asset.

### NFR-10 Single Pipeline Description

The pipeline graph (jobs, tables, dependencies, checks) must be declared in one place, independent of the orchestrator, and verified against the job scripts by automated tests.

### NFR-11 Consistent Python Runtime

Spark drivers, Spark workers, the orchestrator, and the notebook lab must use the same Python minor version.

## Module 5 Additions

### FR-12 Write-Audit-Publish

An orchestrated run must write its tables to an isolated catalog branch and publish them to `main` in one atomic step, only after every ERROR-severity check in the run passed. A failed run must leave `main` unchanged and keep its branch for inspection.

### FR-13 Second Query Engine

Published tables (and any branch) must be queryable read-only from an engine that does not need the Spark cluster, through the same catalog and table names.

### NFR-12 Open Catalog Protocol

Engines must reach the catalog through the Iceberg REST protocol, so adding an engine needs configuration only.

## Module 6 Additions

### FR-14 Contract-Driven Pipeline

The data contract must drive Bronze ingestion (source file and expected columns), the baseline Silver record rules, and the schema checks of Silver and Gold tables. A table that does not match its contract schema must block downstream assets.

### FR-15 Contract Versioning

Each dataset in the contract must have a semantic version. A breaking schema change (removed column, changed type or nullability, changed key or grain) must not merge without a major version bump, and an added column without at least a minor bump.

### FR-16 Lineage Events

Every job must report what it read and wrote in an open lineage format, with the written schema, row count, table version, and check results, linked to the orchestrator run that started it.

### NFR-13 Ownership and Freshness

Every dataset must declare an owner and freshness expectations, and the orchestrator must evaluate them.

### NFR-14 Lineage Is Non-Blocking

Lineage delivery must never fail or noticeably slow a job.

## Module 7 Additions

### FR-17 Agent Tools

Agents must be able to list and describe datasets, read run status, step errors and check results, read lineage, list branches, inspect quarantined rows and source files, and query tables, through one protocol (MCP), without access to the platform's credentials or files.

### FR-18 Agent Evaluations

The platform must inject known faults into a copy of the source data, run the pipeline without publishing, and score an agent's diagnosis of the run against the injected fault. Evaluations must never change the original source files or `main`.

### NFR-15 Read-Only Agent Access

Every tool available to agents in this module must be read-only, declare its permission tier, and refuse statements other than a single SELECT. Write access, if added, must be branch-scoped and kept in a separate tier; publishing to `main` stays a human decision.

### NFR-16 Failure Causes Are Observable

When a job fails, the cause (its exception) must reach the orchestrator's run log, not only the process output, so humans and agents can read it.

## Module 8 Additions

### FR-19 Change Data Capture

The platform must load inserts, updates, and deletes from the operational database into Bronze from its change log, reading only the changes since the last published load. Reading the same changes twice must not change the result.

### FR-20 Incremental Processing

Silver must process only the records whose source rows, or whose parent rows through the contract's foreign keys, changed since the last published run, and give the same result as a full rebuild.

### NFR-17 Offsets Follow Publication

The position up to which changes were consumed must be published together with the data it produced. A failed or unpublished run must not advance it.

### NFR-18 Ingestion Health Is Observable

The state of the change feed (capture running or not, events not yet loaded, change log retained at the source) must be visible to humans in the orchestrator and to agents through a read-only tool.
