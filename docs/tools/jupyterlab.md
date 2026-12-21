# JupyterLab

## What it is in NovaLake

JupyterLab is an optional notebook lab on the same Python and Spark as the workers, for exploring tables. It runs only with the `lab` profile, and its notebooks live in `notebooks/`. Since Module 1 ([ADR-006](../decisions.md#adr-006-add-notebook-ux-as-optional-lab-profile)).

## How to reach it

- Start it: `.\scripts\run_lab.ps1 up` (stop: `down`); check it: `.\scripts\lab_health.ps1`.
- UI: http://lab.novalake.localhost (or http://localhost:8888), container `novalake-notebook-lab`.
- How the notebooks are organized: `notebooks/README.md`.

## Common tasks

- Explore a table with Spark from a notebook, on a branch: the lab uses the same settings as the jobs (`core/config.py`).
- Check the lab is up: the console's home page shows JupyterLab as off, not down, when the profile is not running.

## Good practices

- Notebooks are for exploration only; pipeline logic lives in Python modules ([`CLAUDE.md`](../../CLAUDE.md), boundaries).
- Read from notebooks; tables are written only by the pipeline's jobs, through checks ([`CLAUDE.md`](../../CLAUDE.md), conventions).
- Do not commit a notebook's execution outputs: they are local results, not code ([ADR-006](../decisions.md#adr-006-add-notebook-ux-as-optional-lab-profile)).

## Known problems

- **The lab route answers nothing.** The `lab` profile is not running; start it with `run_lab`.
- **The lab does not come back after a restart of Docker.** Its container was created before Module 12 added restart policies, and `run_job up` does not recreate the `lab` profile. Start it once with `run_lab`, which recreates it with the policy (`docker inspect novalake-notebook-lab` shows `unless-stopped`).

## References

- [Module 1 - Lakehouse Foundation](../architecture/module_01_lakehouse_foundation.md).
- [ADR-006](../decisions.md#adr-006-add-notebook-ux-as-optional-lab-profile).
- JupyterLab documentation: https://jupyterlab.readthedocs.io/
