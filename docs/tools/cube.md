# Cube

## What it is in NovaLake

Cube is the semantic layer: it serves the governed measures (revenue, orders, average order value, payment success, delivery rate, …) over the dimensional model (`novalake.model`). Each measure is defined once, in `semantic/model/cubes/*.yml`, with a description, an owner, and a version; flat views for BI tools live in `semantic/model/views/`. Cube reads the model through DuckDB, read-only, on `main` by default; other environments are previews. After each publish, the `semantic/reconciliation` asset checks every measure against the Gold product that computes the same number (`semantic/reconciliation.yaml`). Since Module 10 ([ADR-022](../decisions.md#adr-022-a-semantic-layer-and-bi-a-dimensional-model-cube-and-apache-superset)).

## How to reach it

- REST API: http://localhost:4000/cubejs-api/v1, with a JWT signed with `NOVALAKE_CUBE_API_SECRET`.
- SQL API on the Postgres protocol: localhost:15432 (`NOVALAKE_CUBE_SQL_USER`, `NOVALAKE_CUBE_SQL_PASSWORD`).
- The console's **Metrics** pages, and the read tools `list_metrics` and `query_metric`.

## Common tasks

- Answer a business question: `query_metric` (or a measure's page in the console), never SQL over Gold.
- Preview a measure on another environment: the console's measure page with that environment chosen, or `query_metric` with `env`; never report it as the business's number.
- Check Cube and Superset: `.\scripts\bi_health.ps1`.

## Good practices

- Measures live only in `semantic/model/cubes/*.yml`, with a description, an owner, and a version ([`CLAUDE.md`](../../CLAUDE.md), conventions; checked by `tests/test_semantic_model.py`).
- Changing what a measure computes is L3 with a major version bump, like a Gold KPI ([`governance/framework.yaml`](../../governance/framework.yaml)).
- A measure that a Gold product also computes goes in `semantic/reconciliation.yaml`, and the reconciliation must pass on `main` ([ADR-022](../decisions.md#adr-022-a-semantic-layer-and-bi-a-dimensional-model-cube-and-apache-superset)).
- Cube joins are the contract's relationships between model tables ([ADR-022](../decisions.md#adr-022-a-semantic-layer-and-bi-a-dimensional-model-cube-and-apache-superset)).

## Known problems

- **The reconciliation asset fails after a publish.** A measure and its Gold product disagree: either the measure's definition or the builder changed. The asset's check says which measure and by how much.
- **Requests are refused.** The JWT is not signed with `NOVALAKE_CUBE_API_SECRET`.

## References

- [Module 10 - Semantic Layer and BI](../architecture/module_10_semantic_layer_bi.md).
- [ADR-022](../decisions.md#adr-022-a-semantic-layer-and-bi-a-dimensional-model-cube-and-apache-superset).
- Cube documentation: https://cube.dev/docs
