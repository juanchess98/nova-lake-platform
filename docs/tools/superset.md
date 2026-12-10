# Superset

## What it is in NovaLake

Apache Superset shows the three reference dashboards, built on Cube's views: its datasets are Cube views, and its metrics are only certified measures (`MEASURE(<measure>)`). The dashboards live in the repository, in `bi/dashboards`, as an exported bundle that is imported at every start. Since Module 10 ([ADR-022](../decisions.md#adr-022-a-semantic-layer-and-bi-a-dimensional-model-cube-and-apache-superset)).

## How to reach it

- UI: http://bi.novalake.localhost (or http://localhost:8088). Sign in with `NOVALAKE_SUPERSET_ADMIN_USER` and `NOVALAKE_SUPERSET_ADMIN_PASSWORD` from `.env`.
- The console's measure pages link to the dashboard tiles that use each measure.
- Health of Cube, Superset, and every chart: `.\scripts\bi_health.ps1`.

## Common tasks

- Change a dashboard: edit it in the UI, then `.\scripts\export_dashboards.ps1`, and review the diff of `bi/dashboards` before committing.
- Check every chart returns data: `.\scripts\bi_health.ps1`.

## Good practices

- Datasets are Cube views, never custom SQL; metrics are only certified `MEASURE(<measure>)`, without ad hoc aggregates or calculated columns ([`CLAUDE.md`](../../CLAUDE.md), conventions; checked by `tests/test_bi_dashboards.py`).
- A metric a view lacks is a new governed measure first, in Cube ([ADR-022](../decisions.md#adr-022-a-semantic-layer-and-bi-a-dimensional-model-cube-and-apache-superset)).
- Export after every change in the UI: the next start overwrites what is only in Superset ([`CLAUDE.md`](../../CLAUDE.md), conventions).

## Known problems

- **A dashboard change disappeared.** It was not exported; the start imported `bi/dashboards` over it. Redo it and export.
- **Superset asks for a login again.** It keeps its own session behind the gateway.

## References

- [Module 10 - Semantic Layer and BI](../architecture/module_10_semantic_layer_bi.md).
- [ADR-022](../decisions.md#adr-022-a-semantic-layer-and-bi-a-dimensional-model-cube-and-apache-superset).
- Superset documentation: https://superset.apache.org/docs/intro
