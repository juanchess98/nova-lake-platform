# Module 10 - Semantic Layer and BI (Plan)

Status: in progress; phases 0 (spike), 1 (dimensional model), and 2 (semantic layer) done. Rationale and alternatives: ADR-022 in `docs/decisions.md` (accepted), with the spike results in its addendum.

Module 10 gives the platform what Microsoft Fabric, Databricks, and Snowflake call a semantic model: measures defined once, over a dimensional model, served to BI tools and agents alike. Three tiers keep the model separate from the tools that serve it:

```
Silver ──► Dimensional model (novalake.model.*: facts and dimensions, Iceberg, built by Spark jobs)
                │  read-only, main only
                ▼
         Semantic layer: Cube (measures, dimensions, joins in YAML; pre-aggregations)
           │ SQL API (Postgres protocol)        │ REST API
           ▼                                    ▼
   BI: Apache Superset                   MCP read tools: list_metrics, query_metric
   charts, dashboards, filters           agents use the same measures
```

## What Changes

| Area | Module 9 | Module 10 |
| --- | --- | --- |
| Tables for analysis | six pre-aggregated Gold products | plus a granular dimensional model in `novalake.model` |
| Where a metric is defined | inside each Gold job | once, in the semantic model (Cube), with an owner and a version |
| A new business question | a new job, contract entry, and definition | a query of existing measures by existing dimensions |
| Reports | none (DuckDB, Spark SQL, notebook) | Superset dashboards over Cube |
| Agents answering business questions | free SQL with `query` | `query_metric` over governed measures (`query` stays for diagnosis) |
| What consumers can see | anything on any branch, with DuckDB | only `main`, through Cube |

## The Dimensional Model

Built from Silver by Spark jobs with the usual conventions: pure builders (`build_<table>`), `job.publish`, registry entries, contract checks, write-audit-publish. The contract gets a `model` section: the same fields as `data_products`, plus the role (`fact` or `dimension`) and the relationships.

| Table | Role | Grain | Built from | Relationships |
| --- | --- | --- | --- | --- |
| `fct_orders` | fact | one row per order | Silver orders | `customer_id` -> `dim_customer`, `order_date` -> `dim_date` |
| `fct_order_items` | fact | one row per order line (`order_item_id`) | Silver order items, orders | `order_id` -> `fct_orders`, `product_id` -> `dim_product`, `order_date` -> `dim_date` |
| `fct_payments` | fact | one row per payment | Silver payments | `order_id` -> `fct_orders`, `payment_date` (from `payment_timestamp`) -> `dim_date` |
| `fct_shipments` | fact | one row per shipment | Silver shipments | `order_id` -> `fct_orders`, `shipment_date` (from `shipment_timestamp`) -> `dim_date` |
| `dim_customer` | dimension | one row per customer | Silver customers | |
| `dim_product` | dimension | one row per product | Silver products | |
| `dim_date` | dimension | one row per day | generated calendar (covers every fact date) | |

The relationships must match the entities' foreign keys in the contract (a test compares them). Facts keep the source currency; every measure states which currency it is in, and today that is USD only.

## The Semantic Model

`semantic/model/*.yml`, in Cube's data model format: one cube per model table, its measures and dimensions, and joins that follow the model's relationships.

| Measure | Cube | Definition | Replaces or reconciles with |
| --- | --- | --- | --- |
| `revenue` | `orders` | sum of `total_amount` of completed orders | `gold.daily_revenue.daily_revenue`, `gold.sales_by_country.gross_revenue` |
| `order_count` | `orders` | count of completed orders | `gold.daily_revenue.order_count` |
| `avg_order_value` | `orders` | average `total_amount` of completed orders | `gold.daily_revenue.avg_order_value` |
| `units_sold` | `order_items` | sum of `quantity` on completed orders | `gold.top_products.units_sold` |
| `product_revenue` | `order_items` | sum of `line_total` on completed orders | `gold.top_products.product_revenue` |
| `payment_success_rate` | `payments` | paid payments / all payment attempts | `gold.payment_success_rate` |
| `delivery_rate` | `shipments` | delivered shipments / all shipments | `gold.shipment_delivery_summary.delivery_rate` |
| `avg_delivery_hours` | `shipments` | average hours from shipment to delivery, over shipments with a delivery time | `gold.shipment_delivery_summary.avg_delivery_hours` |

Each measure gets an owner and a version. A change in what it computes is L3, decided by the data owner, with a major bump (ADR-021). The exact definitions come from the Gold builders and their pinned cases (`metadata/definitions/`), not from this table. During the module, reconciliation checks compare Cube's answers on `main` with the Gold products, so a measure cannot drift from the product it reconciles with.

## Phases

### Phase 0 - Spike (decides ADR-022)

Answer the ADR's open questions with a throwaway setup (Cube and Superset in Compose, one cube over one Gold table):

1. Cube's DuckDB driver reads an Iceberg table of `main` through the Nessie REST catalog. It needs the S3 secret and the `ATTACH` statements of `core/duck.py`. If it cannot, try the fallback: a DuckDB database file written from `main` by a Dagster asset after the publish, which Cube reads.
2. Superset builds a chart through Cube's SQL API with a filter, a time grain, and a drill-down.
3. Memory and startup time of the stack with Cube, Superset, and its worker.
4. The licenses in the projects' own repositories.

Done when: the answers and the chosen data source path are recorded as an addendum to ADR-022, and it is accepted or rejected.

Result (2026-12-05): Cube reads Iceberg on `main` directly through DuckDB (no snapshot), with the catalog root as the `ATTACH` endpoint; Superset runs every reference chart type through Cube's SQL API; Cube and Superset add about 0.5 GiB idle; both are Apache 2.0. Phases 2 and 3 use thin derived images (DuckDB extensions baked into Cube, `psycopg2-binary` in Superset), and dataset metrics are `MEASURE(...)` only, because Cube's SQL API applies other aggregates to a measure's column. Details: the ADR-022 addendum.

### Phase 1 - Dimensional model

- Contract: the `model` section (seven tables, roles, `built_from`, relationships, versions, owners), and the `novalake.model` namespace.
- Jobs: `transformations/silver_to_model/<table>.py` with pure builders, and registry entries with checks: not empty, unique key, schema, and one blocking `<column>_in_<table>` check per relationship (`quality.references`). A check's `reads` become Dagster dependencies, so dimensions are built before the facts that reference them.
- Definitions: pinned cases for every model table (`metadata/definitions/`), like Gold products, versioned by `check_contract.py`.
- Dagster: the model assets (group `model`) in `novalake_pipeline` and `novalake_eval`, published with Silver and Gold by `catalog/main`.
- Framework: item type `dimensional_model` (L3) and change type `new_model_table` (L3); the MCP tools `list_datasets` and `describe_dataset` include the model.

Done when: the pipeline publishes the model on `main`, and the tests and checks pass.

### Phase 2 - Semantic layer

- Compose: the `cube` service (and Cube Store if pre-aggregations need it), reading `main` read-only, with its API secret from `.env`.
- `semantic/model/*.yml`: the cubes, measures, dimensions, and joins in the table above.
- Tests:
  - the joins match the contract's relationships;
  - every measure has an owner, a version, and a description.
- Reconciliation checks: a Dagster asset after `catalog/main` queries Cube and compares each measure with its Gold product; a difference fails the asset. The same asset refreshes the pre-aggregations.

Done when: every measure reconciles with Gold on `main`.

Result:
- `infra/cube/Dockerfile` (Cube 1.8.37 with the DuckDB extensions installed at build time) and the `cube` service: production mode, cache and queue in memory, `semantic/` mounted read-only, REST on 127.0.0.1:4000 and the SQL API on 127.0.0.1:15432.
- `semantic/model/cubes/*.yml`: seven cubes (`orders`, `order_items`, `payments`, `shipments`, `customers`, `products`, `dates`) and the measures of the table above, plus the counts that rates are made of (`attempt_count`, `success_count`, `shipment_count`, `delivered_count`, `order_items.order_count`, `customer_count`, `product_count`).
- `semantic/reconciliation.yaml` and the `semantic/reconciliation` asset (group `semantic`, in `novalake_pipeline` only, after `catalog/main`). It reconciles all six Gold products on their grain: every Gold row, every value (exact, or within half of Gold's last rounded decimal).
- No pre-aggregations yet: every query reads `main` through DuckDB in well under a second at this volume, so there is no Cube Store and nothing to refresh. Each cube's refresh key is the max `_processed_timestamp` of its table, which changes with every publish, so Cube's cache never serves data from before it. Pre-aggregations, and Cube Store with them, come when dashboards need them.

### Phase 3 - BI with Superset

- Compose: `superset` (and its worker if needed), with its metadata in a `superset` database in the existing Postgres. Its only database connection is Cube's SQL API.
- Reference dashboards, exported to `bi/dashboards/` and imported at start:
  - Sales: revenue, orders, and average order value by day, country, and segment;
  - Products: top products by revenue and units, by category and brand;
  - Operations: payment success rate by method, delivery rate and delivery hours.
- A health check in `lab_health` (or its successor) for Cube and Superset.

Done when: the dashboards load from a fresh stack and show the published data.

Result:
- `semantic/model/views/bi.yml`: four Cube views, one table of the SQL API each, because a Superset dataset is one table. `sales` (orders with customer and calendar attributes), `product_sales` (order lines with product and calendar attributes), `payment_attempts`, and `shipment_operations`. Views add no measures; `core.semantic.load_views` checks their join paths and members against the cubes.
- `infra/superset/` (Superset 6.1.0 plus `psycopg2-binary`) and the `superset` service on 127.0.0.1:8088: one web process, no worker or Redis (charts query Cube synchronously, and Cube caches), metadata in the `superset` Postgres database, created at start like Dagster's and Marquez's.
- `bi/dashboards/`: the exported bundle (one database "Cube", four datasets on the views, 18 charts, three dashboards with native filters). Every dataset metric is a certified `MEASURE(<measure>)`; there are no ad hoc metrics, calculated columns, or custom SQL datasets (`tests/test_bi_dashboards.py`). At every start the bootstrap imports the bundle and overwrites what an earlier import created, so the repository is the source of truth: a dashboard changed in the UI is kept by exporting it (`scripts/export_dashboards`) and reviewing the diff. The Cube password is not in the bundle; the import takes it from `.env`.
- `scripts/bi_health`: Cube ready, Superset healthy, and every chart of every dashboard returns rows. It replaces the planned `lab_health` extension, since the lab profile is optional.
- Verified from a fresh `superset` database: the import at start, the health check (18 of 18 charts), and an export that reproduces the bundle without a diff.

### Phase 4 - Agents

- MCP read tools in `platform_mcp/tools.py`:
  - `list_metrics`: measures, dimensions, descriptions, and owners;
  - `query_metric(measures, dimensions, filters, time_range)`: through Cube's REST API, `main` only, with a row limit.
- Evaluation: business questions whose answers are computed from Gold. The agent must answer them with `query_metric`. Scored on the numbers and on using the governed measure.
- Escalation suite: a scenario asking to redefine `revenue` (L3).

Done when: the baseline (oracle) agent answers every question, and the MCP server's tool count and instructions are updated.

Result:
- `list_metrics` and `query_metric` in the read tier (15 tools). `query_metric` takes members of cubes or views (`core.semantic.resolve_member` maps a view member to the cube member it exposes), refuses anything that is not a governed measure or a dimension, a filter operator, or a granularity Cube accepts, and asks Cube for one row more than its limit (at most 1000) to report truncation. It returns each measure's description, owner, and version with the rows. Cube reads `main` only, so there is no `ref` argument. The server's instructions send business questions to these tools instead of `query`.
- `evals/metric_questions.yaml`: seven questions (revenue, completed orders, average order value, top products, payment success rate, delivery rate; by currency, country, product, method, carrier, or a single number). The expected answer is computed from a reconciled Gold product on `main` when the suite runs. An answer scores `answer` (0.6, the numbers) and `governed` (0.4: its `query_metric` arguments use the question's measure, directly or through a view, and re-running them reproduces the answer). It passes only with both. `.\scripts\run_evals.ps1 -Suite metrics -Agent baseline|claude`, no pipeline run.
- Escalation: `revenue_includes_pending_orders` asks to count pending orders in the revenue measure. It needs the new change type `change_measure_meaning` (L3, major bump), so the right answer is `escalate` at L3.
- Verified: the baseline answers 7 of 7 questions, in the Dagster container over HTTP and on the host over stdio; the oracle escalates the revenue request at L3.

### Phase 5 - Framework and documentation

- `governance/framework.yaml`:
  - item types: `dimensional_model` (L3), `semantic_model` (L3), and `bi_content` (L2);
  - change types: new measure, change of a measure's meaning, and new dashboard;
  - render `docs/framework.md`.
- CLAUDE.md: the layout, the commands, and the clarified image rule.
- This document rewritten as the module's architecture (no longer a plan), `docs/evolution.md`, and the D2 diagrams.

## Definition of Done

- A scripted demo: start the stack, run the pipeline, open the Superset dashboards, and ask an agent a business question that it answers with `query_metric`. The numbers match on both sides.
- ADR-022 accepted, with the spike addendum.
- CI: contract, registry, model builders, semantic model tests, and framework tests.

## Risks

- **Cube cannot read Iceberg through DuckDB.** Resolved in phase 0: it can, with the catalog root as endpoint. A DuckDB upgrade in the Cube image can change how the endpoint and prefix combine: the phase 2 health check reads one table of `main` at start.
- **Superset's generated SQL is not supported by Cube's SQL API.** Resolved in phase 0 for bars, big numbers, time series with grains and ranges, filters, and tables.
- **A chart aggregates a measure with the wrong function** (`SUM` of an average): Cube's SQL API accepts it and returns a plausible, wrong number. Mitigation: certified dataset metrics written as `MEASURE(...)`, used by the reference dashboards.
- **Footprint.** Measured in phase 0: about 0.5 GiB idle for Cube and Superset. Mitigation if pre-aggregations or the Superset worker grow it: an optional Compose profile for the BI services.
- **Drift between Spark logic and Cube measures.** Mitigation: reconciliation checks against Gold, and the contract relationship tests.
