# Marquez

## What it is in NovaLake

Marquez collects the OpenLineage events every job sends (`core/lineage.py`): which run read and wrote which dataset, from the raw files and the CDC topics down to Gold and the model. Each environment reports in its own namespace (`novalake` for production, `novalake-uat`, `novalake-dev`, `novalake-feature-<name>`), so lineage never mixes environments. The emitter does not block: a job runs even when Marquez is down. Since Module 6 ([ADR-015](../decisions.md#adr-015-openlineage-events-and-marquez)).

## How to reach it

- UI: http://lineage.novalake.localhost (or http://localhost:3001).
- API: http://localhost:5000/api/v1 (for example `/namespaces`).
- The console's asset pages draw the lineage one step up and down, and link to Marquez for the full graph. The read tool `get_lineage` takes `env`.

## Common tasks

- Find where a table comes from: its asset page in the console, then **Lineage** in Marquez.
- Check an environment reported its runs: `curl -s http://localhost:5000/api/v1/namespaces` lists the namespaces and when each was updated.

## Good practices

- Send lineage only through `spark_job` and `core/lineage.py`, so every event carries the run, its parent Dagster run, and the environment's namespace ([ADR-015](../decisions.md#adr-015-openlineage-events-and-marquez)).
- Read lineage in the environment you are looking at; production's is `novalake` ([ADR-024](../decisions.md#adr-024-environments-feature-branches-and-actions-from-the-console)).

## Known problems

- **A job is missing from the graph.** Marquez was down during the run; the emitter does not retry. The next run reports it again.
- **Old jobs in the `novalake` namespace.** Runs from before environments reported there too; they stay as history.

## References

- [Module 6 - Data Contracts and Lineage](../architecture/module_06_contracts_and_lineage.md).
- [ADR-015](../decisions.md#adr-015-openlineage-events-and-marquez).
- OpenLineage: https://openlineage.io/docs/; Marquez: https://marquezproject.ai/
