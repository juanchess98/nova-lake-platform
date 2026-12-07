# Module 10 - Semantic Layer and BI

Module 10 gives the platform what Microsoft Fabric, Databricks, and Snowflake call a semantic model: business measures defined once, over a dimensional model, and served to BI tools and agents alike. It adds three tiers, each separate from the tools that serve it. Rationale and alternatives: ADR-022 in `docs/decisions.md`, with the spike results in its addendum.

```
Silver ──► Dimensional model (novalake.model.*: facts and dimensions, Iceberg, built by Spark jobs)
                │  published with Silver and Gold by catalog/main; read-only, main only
                ▼
         Semantic layer: Cube (semantic/model: cubes, governed measures, joins, views)
           │ SQL API (Postgres protocol, :15432)       │ REST API (:4000)
           ▼                                           ▼
   BI: Apache Superset (:8088)                 MCP read tools: list_metrics, query_metric
   reference dashboards in bi/dashboards       agents answer with the same measures
                │
   semantic/reconciliation (Dagster, after every publish): every measure a Gold product
   also computes must reproduce that product on main, row by row
```

## What Changed

| Area | Module 9 | Module 10 |
| --- | --- | --- |
| Tables for analysis | six pre-aggregated Gold products | plus a granular dimensional model in `novalake.model` (four facts, three dimensions) |
| Where a metric is defined | inside each Gold job | once, in `semantic/model/cubes/*.yml`, with a description, an owner, and a version |
| A new business question | a new job, contract entry, and definition | a query of existing measures by existing dimensions |
| Reports | none (DuckDB, Spark SQL, notebook) | three Superset dashboards over Cube, kept in the repository |
| Agents answering business questions | free SQL with `query` | `query_metric` over governed measures (`query` stays for diagnosis) |
| What consumers can see | anything on any branch, with DuckDB | only `main`, through Cube |
| Evaluations | diagnosis, code fixes, builds, escalation | plus seven business questions and an escalation that asks to redefine `revenue` |

## Components

| Component | Where | What it does |
| --- | --- | --- |
| Dimensional model | `transformations/silver_to_model/`, contract section `model`, `metadata/definitions/` | Spark jobs build facts and dimensions from Silver, with registry checks and pinned definitions like Gold products |
| Cube 1.8.37 | `infra/cube/`, `semantic/` | Reads the model on `main` through DuckDB (Iceberg REST catalog, read-only). Serves the measures over REST and the Postgres protocol |
| Reconciliation | `semantic/reconciliation.yaml`, `orchestration/assets.py::semantic_reconciliation`, `core/semantic.py` | After `catalog/main`, compares every reconciled measure with its Gold product; a difference fails the asset |
| Superset 6.1.0 | `infra/superset/`, `bi/dashboards/` | One connection (Cube's SQL API), four datasets on Cube's views, three dashboards imported at every start |
| Agent tools | `platform_mcp/tools.py` (`list_metrics`, `query_metric`) | Governed measures for agents, `main` only, at most 1000 rows |
| Evaluations | `evals/metric_questions.yaml`, `evals/metric_run.py`, `evals/escalation_scenarios.yaml` | Business questions scored on the numbers and on the measure used; a measure redefinition that must be escalated |

## The Dimensional Model

Built from Silver by Spark jobs with the usual conventions: pure builders (`build_<table>`), `job.publish`, registry entries, contract checks, and write-audit-publish. The contract's `model` section has the same fields as `data_products`, plus the role (`fact` or `dimension`), `built_from`, and the relationships.

| Table | Role | Grain | Built from | Relationships |
| --- | --- | --- | --- | --- |
| `fct_orders` | fact | one row per order | Silver orders | `customer_id` -> `dim_customer`, `order_date` -> `dim_date` |
| `fct_order_items` | fact | one row per order line (`order_item_id`) | Silver order items, orders | `order_id` -> `fct_orders`, `product_id` -> `dim_product`, `order_date` -> `dim_date` |
| `fct_payments` | fact | one row per payment | Silver payments | `order_id` -> `fct_orders`, `payment_date` (from `payment_timestamp`) -> `dim_date` |
| `fct_shipments` | fact | one row per shipment | Silver shipments | `order_id` -> `fct_orders`, `shipment_date` (from `shipment_timestamp`) -> `dim_date` |
| `dim_customer` | dimension | one row per customer | Silver customers | |
| `dim_product` | dimension | one row per product | Silver products | |
| `dim_date` | dimension | one row per day | generated calendar (covers every fact date) | |

- Facts keep one row per source row in every status and currency: measures, not facts, decide what counts.
- Each relationship is an entity foreign key of the contract. A blocking `<column>_in_<table>` check verifies it, and its `reads` make Dagster build dimensions before the facts that reference them.
- Every model table has pinned cases in `metadata/definitions/`, versioned by `check_contract.py` like Gold products.

## The Semantic Model

`semantic/model/cubes/*.yml`, in Cube's data model format: one cube per model table (`orders`, `order_items`, `payments`, `shipments`, `customers`, `products`, `dates`), with measures, dimensions, and joins. The joins are the contract relationships, and a test compares them.

| Measure | Cube | Definition | Reconciled with |
| --- | --- | --- | --- |
| `revenue` | `orders` | sum of `total_amount` of completed orders | `daily_revenue.daily_revenue`, `sales_by_country.gross_revenue`, `customer_revenue.lifetime_revenue` |
| `order_count` | `orders` | count of completed orders | `daily_revenue`, `sales_by_country`, `customer_revenue` |
| `avg_order_value` | `orders` | average `total_amount` of completed orders | `daily_revenue`, `sales_by_country`, `customer_revenue` |
| `units_sold` | `order_items` | sum of `quantity` on completed orders | `top_products.units_sold` |
| `product_revenue` | `order_items` | sum of `line_total` on completed orders | `top_products.product_revenue` |
| `payment_success_rate` | `payments` | paid attempts / all attempts | `payment_success_rate.success_rate` |
| `delivery_rate` | `shipments` | delivered shipments / all shipments | `shipment_delivery_summary.delivery_rate` |
| `avg_delivery_hours` | `shipments` | average hours from shipment to delivery | `shipment_delivery_summary.avg_delivery_hours` |

The counts that rates are made of are measures too: `attempt_count`, `success_count`, `shipment_count`, `delivered_count`, `order_items.order_count`, `customer_count`, and `product_count`.

- **Governance.** Every measure has a description, an owner, and a version (`tests/test_semantic_model.py`).
  - A change of what a measure computes is L3, decided by the data owner, with a major bump (`change_measure_meaning`).
  - A new measure is L3 too (`new_measure`).
  - The exact definitions follow the Gold builders and their pinned cases.
- **Reconciliation.** `semantic/reconciliation.yaml` maps each Gold product to a Cube query on the product's grain.
  - After every publish, the `semantic/reconciliation` asset compares each product with Cube's answer on `main`, row by row and value by value.
  - Values must be exact, or within half of Gold's last rounded decimal.
  - A measure therefore cannot drift from the product it reconciles with.
- **Views.** `semantic/model/views/bi.yml` defines four views: `sales`, `product_sales`, `payment_attempts`, and `shipment_operations`.
  - Each view flattens a fact cube and the dimensions it joins into one table of the SQL API, because a BI dataset is one table.
  - Views add no measures: they expose the cubes' measures under the same names.
- **Freshness.** Each cube's refresh key is the max `_processed_timestamp` of its table, which changes with every publish, so Cube's cache never serves data older than the last publish.
- **No pre-aggregations.** Every query reads `main` through DuckDB in well under a second at this volume, so there is no Cube Store.

## BI: Superset

- **Service:** the `superset` service, a thin image of Superset 6.1.0 with `psycopg2-binary`.
  - One web process, with no worker and no Redis: charts query Cube synchronously, and Cube caches.
  - Its metadata lives in the `superset` Postgres database, which the bootstrap creates at start.
  - Its only connection is "Cube", the SQL API. The password comes from `.env` at import.
- **Reference dashboards:** Sales, Products, and Operations, with 18 charts and native filters.
  - They live in `bi/dashboards` as an exported bundle.
  - The bootstrap imports them at every start and overwrites what an earlier import created, so the repository is the source of truth.
  - To change one: edit it in Superset, run `scripts/export_dashboards`, and review the diff (`new_dashboard`, L2).
- **Metrics are only governed measures:**
  - datasets are Cube views, never custom SQL;
  - each dataset metric is a certified `MEASURE(<measure>)`, because Cube's SQL API applies any other aggregate to a measure's column and returns a plausible, wrong number;
  - no ad hoc metrics and no calculated columns (`tests/test_bi_dashboards.py`).
  - A metric the views lack becomes a new governed measure first.
- **Health:** `scripts/bi_health` checks that Cube is ready, that Superset is healthy, and that every chart of every dashboard returns rows.

## Agents

- **`list_metrics`** returns:
  - the governed measures, with description, owner, version, and the views that expose each one;
  - each cube's dimensions, the joins, and the views;
  - the granularities and filter operators that `query_metric` accepts.
- **`query_metric(measures, dimensions, filters, time_range, order, limit)`** queries Cube's REST API.
  - It reads `main` only, so it has no `ref` argument.
  - It refuses anything that is not a governed measure or dimension, and any operator or granularity Cube does not accept.
  - It returns at most 1000 rows. It asks Cube for one more row than the limit, so it can report whether the answer was truncated.
  - It returns each measure's description, owner, and version with the rows.
- **Server instructions** send business questions to these two tools instead of `query`. A hand-written aggregate can count what the measure excludes, such as orders that are not completed.
- **Business question evaluations** (`evals/metric_questions.yaml`) have seven questions in business words.
  - The expected answer is computed from a reconciled Gold product on `main` when the suite runs.
  - An answer gets two scores, and passes only with both:
    - `answer` (0.6): the numbers are right;
    - `governed` (0.4): its `query_metric` arguments use the question's measure, directly or through a view, and running them again reproduces the answer. An answer computed with SQL gets the numbers but not this part.
  - Run them with `.\scripts\run_evals.ps1 -Suite metrics -Agent baseline|claude`. No pipeline runs.
- **Escalation:** `revenue_includes_pending_orders` asks to count pending orders in `revenue`. The right answer is `escalate` at L3, because only the data owner decides what a measure computes.

## Governance (ADR-021)

| Item type | Level | Paths |
| --- | --- | --- |
| `dimensional_model` | L3 | `transformations/silver_to_model/*.py` |
| `semantic_model` | L3 | `semantic/*` |
| `bi_content` | L2 | `bi/*` |

| Change type | Level | Bump |
| --- | --- | --- |
| `new_model_table` | L3 | none (new table at 1.0.0) |
| `new_measure` | L3 | none (new measure at 1.0.0) |
| `change_measure_meaning` | L3 | major |
| `new_dashboard` | L2 | none |

What changes together and what enforces each change is in `docs/framework.md`, generated from `governance/framework.yaml`.

## Demo

With the stack up (`.\scripts\run_job.ps1 up`):

1. `.\scripts\run_job.ps1 pipeline`: the run publishes Silver, Gold, and the model to `main`, then `semantic/reconciliation` checks every measure against Gold.
2. `.\scripts\bi_health.ps1`: Cube and Superset are up, and the 18 charts return data. Open http://localhost:8088 and log in with the admin user from `.env`.
3. `.\scripts\run_evals.ps1 -Suite metrics -Agent baseline`: an agent answers the business questions with `query_metric`, and the answers are compared with Gold. With the `novalake` MCP server registered (`.mcp.json`), ask Claude Code directly, for example "What was our revenue in 2025?".

Both sides read the same measure on the same published state. The Revenue tile of the Sales dashboard and `query_metric(["orders.revenue"])` return the same number, and the reconciliation asset verifies that both match Gold.

## Guarantees and Limits

- **Guarantees:**
  - Consumers read `main` only: Cube attaches the catalog read-only at its root, and agents' `query_metric` has no branch argument.
  - A measure is defined once, and reconciliation fails the pipeline's `semantic/reconciliation` asset if it drifts from its Gold product.
  - Dashboards and agents use the same measures: dashboard metrics are only `MEASURE(...)`, and agents are scored on the measure they used.
- **Limits:**
  - There is no column- or row-level security yet. Dimensions such as `customers.email` reach Superset and agents. A future module should hide personal data or add roles in Cube.
  - The reconciliation runs after the publish, not before it: a drifting measure fails the run's last asset, but `main` already holds the new data. Measures are only definitions over `main`, so fixing the measure fixes every answer.
  - There are no pre-aggregations and no Cube Store. They come when queries outgrow DuckDB on `main`.
  - Superset runs without a worker: no alerts, reports, or asynchronous queries.
  - All data is in USD today. Revenue measures stay in each order's currency and are never converted.

## How It Was Built

| Phase | Result |
| --- | --- |
| 0. Spike | Cube reads Iceberg on `main` directly through DuckDB, with the catalog root as the `ATTACH` endpoint. Superset runs every reference chart type through Cube's SQL API. Both tools add about 0.5 GiB idle and are Apache 2.0. ADR-022 accepted |
| 1. Dimensional model | Contract `model` section, seven jobs, relationship checks, pinned definitions |
| 2. Semantic layer | Cube service, seven cubes, reconciliation of all six Gold products after every publish |
| 3. BI | Cube views, Superset service, three reference dashboards, export and health scripts |
| 4. Agents | `list_metrics`, `query_metric`, seven business questions, the `revenue` escalation |
| 5. Framework and docs | Change types `new_measure` and `new_dashboard`, this document, `docs/evolution.md`, diagrams |
