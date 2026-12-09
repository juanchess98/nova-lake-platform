# Module 11 Phase 6 - Environments, Feature Branches, and Actions from the Console (Plan)

Status: done. Phases 6.1 (environments), 6.2 (actions and features), 6.3 (development from the console), 6.4 (visual pass), and 6.5 (framework and documentation) are complete. ADR-024 is accepted. The current architecture is in `module_11_platform_console.md`; this document keeps the plan and each phase's result. Rationale, alternatives, and the spike results: ADR-024 in `docs/decisions.md`.

Module 11 gave people one address and a read-only console. Phase 6 turns the console into a place to work end to end:

- **environments** (`dev`, `uat`, `main`) that pair a git branch (code) with a Nessie branch (data);
- **feature branches** created from an environment, with their own code and data;
- **promotion** of code from `dev` to `uat` to `main` through pull requests, after which each environment rebuilds its own data;
- **actions** in the console, each confirmed by the person and recorded as a Dagster run;
- a **visual pass** on the console: charts, a run timeline, a lineage graph, live runs.

```
                 git (code)                           Nessie (data)
feature/x ──PR──► dev ──PR──► uat ──PR──► main        feature/x   dev   uat   main
    │              │           │           │              ▲        ▲     ▲      ▲
    │              │           │           │              │ fork   │     │      │
    └── worktree ──┴── worktree┴── worktree┘              │        │     │      │
          │              │           │                    │        │     │      │
          ▼              ▼           ▼                    │        │     │      │
     Dagster run ─► run-<id> forked from the environment's branch ─► checks ─► publish into it
                    (partition = environment; code from the environment's worktree)

Each environment owns its data: written only by its own runs, with its own CDC offsets.
Promotion moves code (a pull request); the target environment then rebuilds and publishes.
```

## What Changes

| Area | Module 11 | Phase 6 |
| --- | --- | --- |
| Where a change lives before production | an evaluation run that never publishes, or nowhere | a feature, then `dev`, then `uat`, each with its own data |
| What a run publishes into | `main` | the run's environment (its Dagster partition) |
| Which code a run executes | the project checkout | the worktree of the run's environment or feature |
| How a change reaches production | a pull request into `main`, then the next scheduled run | pull requests `feature` to `dev` to `uat` to `main`, with a run in each environment that must pass |
| What the console shows | `main` | the environment chosen in the top bar, on every page |
| What a person can do from the console | read, and follow links | read, and six confirmed actions recorded in Dagster |
| Lineage | one namespace | one namespace per environment |
| Measures | `main` | `main`, and previews in `dev`, `uat`, and features |

## Environments

`governance/environments.yaml` defines them:

| Environment | Git branch | Nessie branch | Promoted from | Schedule | Lineage namespace |
| --- | --- | --- | --- | --- | --- |
| `main` (production) | `main` | `main` | `uat` | daily | `novalake` |
| `uat` | `uat` | `uat` | `dev` | on demand | `novalake-uat` |
| `dev` | `dev` | `dev` | features | on demand | `novalake-dev` |
| feature | `feature/<name>` | `feature/<name>` | none | on demand | `novalake-feature-<name>` |

Rules:

- A run forks `run-<id>` from its environment's Nessie branch and publishes into it only if every blocking check passed (write-audit-publish, unchanged).
- Data never moves between environments. Promotion moves code; the target environment rebuilds.
- A promotion pull request can be opened only when the source environment's latest run, at the commit being promoted, passed.
- Features never publish into `dev`, `uat`, or `main`. Agent workspaces are features owned by an agent.

## Console Actions

| Action | What it changes | Recorded as |
| --- | --- | --- |
| Create a feature | a git branch and worktree, and a Nessie branch forked from the environment | a `novalake_ops` run |
| Run the pipeline | a `run-<id>` branch, and the environment's data if every blocking check passes | a `novalake_ops` run, and the `novalake_pipeline` run of the environment's partition it launches |
| Open a promotion pull request | a pull request between the environments' git branches | a `novalake_ops` run, and the pull request |
| Delete a feature | its worktree, its git branch once merged, and its Nessie branch | a `novalake_ops` run |
| Delete a diagnosed run branch | one `run-*` Nessie branch | a `novalake_ops` run |
| Resume the CDC connector | the Debezium connector's state | a `novalake_ops` run |

Every action has a confirmation page that says exactly what will change, and a result page that links to its run. The console never changes state in its own process, and pages still read only through `ReadTier`.

## Phases

### Phase 6.0 - Spike (decides ADR-024)

Answer the open questions of ADR-024 on the running stack, and record the results in an addendum:

1. Cube's DuckDB on a branch other than `main`, and one Cube instance for several environments.
2. Nessie branch names with a slash, through Spark, DuckDB, and Cube.
3. Dagster: run tags or partitions per environment; partitioned asset checks in Dagster 1.13; assets that only a feature's code defines.
4. Where worktrees live and who writes them (git in a container, or a host service), and the host paths for editor links.
5. Opening a pull request from the platform (GitHub CLI and token), and the fallback without a remote.
6. MinIO footprint of three environments, and whether garbage collection is needed.
7. CDC deletes for an environment that has not run for weeks.

Result (2026-12-07): accepted. Spark, DuckDB 2.0, and Cube's driver on DuckDB 2.0 read and write any branch, slashes included (URL-encoded); Dagster 1.13 keeps assets and checks apart per dynamic partition; a code location on the host runs git and `gh` and is recorded in Dagster. Changes for phase 6.1:
- Nessie branches named like git (`feature/x`), URL-encoded in one place;
- Cube's image overrides `@duckdb/node-api` with 2.0.x, and one instance serves every environment;
- environments as Dagster dynamic partitions, and the platform's code location loading from a `main` worktree;
- actions in a `novalake_ops` code location on the host, with Dagster's Postgres host and port from environment variables and a configurable published Postgres port;
- `delete.retention.ms` of 30 days on the CDC topics, and a blocking check on offsets older than it.

Details: the addendum to ADR-024.

### Phase 6.1 - Environments (done)

What was built, and where it differs from the plan below:

- `governance/environments.yaml` (item `environments`, L4, change type `environment_change`), loaded by `core/environments.py` (not `core/config.py`, which stays free of the definition). `dev` and `uat` are local git branches created from `main` by `python -m platform_ops.environments init`, which also keeps one worktree per environment in `../novalake-environments` (`sync <env>|--all`, `list`). Pushing them is a person's decision.
- Dagster: every asset and check is partitioned by `novalake_env`. The run's partition is its environment, and Dagster's own tag `dagster/partition` replaces the planned `novalake/env` for filters. `orchestration/bootstrap_environments.py` creates the environments' Nessie branches and partitions when the daemon starts. The publish asset is `catalog/publish` (the console still reads `catalog__main` in older runs). Runs of production fall back to the project checkout until `main`'s worktree exists; other environments need theirs.
- Deferred to phase 6.2: the platform's code location loading from a `main` worktree. It still loads from the project checkout, while each run executes its environment's worktree.
- Cube needed `contextToOrchestratorId` as well as `contextToAppId`: without it every ref read through the first driver, `main`'s.
- CDC: instead of a blocking check on old offsets, Bronze rebuilds itself from the compacted topic when its last load (`novalake.cdc.loaded_at`) is older than the delete retention, and records `novalake.cdc.rebuilt_at`. Silver rebuilds in full when Bronze, or an ancestor's Bronze, was rebuilt after its watermark: an incremental Silver never saw the keys a rebuild dropped.
- Console: the selector is in the top bar, and a band under it names the environment on every page; outside production it says the numbers are previews.
- Production's runs from before environments have no partition tag, so the read tools count untagged runs as `main`'s.

The plan:

- `governance/environments.yaml`, loaded by `core/config.py`; `dev` and `uat` created from `main`.
- Nessie refs URL-encoded in `core.config.catalog_uri` and `semantic/cube.js`, so feature branches keep their git names.
- Dagster: environments as the dynamic partitions `novalake_env` on every asset and check (with the tag `novalake/env` for filters), the publish asset merging into the run's environment, the code root per environment, the platform's code location loading from a `main` worktree, concurrency by tag (`novalake/kind`), and one lineage namespace per environment.
- MCP read tools: the environment as `ref` everywhere, `query_metric` included (previews outside `main`).
- Cube: `@duckdb/node-api` 2.0.x in its thin image, the ref from the security context, one cache per environment (`contextToAppId`), and the reconciliation run per environment.
- CDC: `delete.retention.ms` of 30 days on the `ops` topics (`cdc-setup`), and a blocking check on environment offsets older than it, with a full Bronze reload.
- Console: a global environment selector (sidebar and `?env=`), and every page reading the chosen environment, with the environment always visible.
- CI on pull requests into `dev`, `uat`, and `main`; `check_contract.py` against the target branch.

### Phase 6.2 - Actions and features

- The `novalake_ops` code location on the host (`python -m platform_ops.server`): worktrees outside the project, git, pushes, and pull requests with the person's own credentials. Dagster's Postgres host and port from environment variables, the published Postgres port configurable (`NOVALAKE_POSTGRES_HOST_PORT`), and `dagster-postgres` in the host requirements.
- `platform_console/operate.py`, with the six actions, their confirmation and result pages; an action whose code location is down says how to start it.
- The features page: each feature with its branch, its runs and checks, its diff against its environment, and its promotion state.
- Agent workspaces listed as features owned by an agent.

Result (2026-12-07): done. The actions are data (`core/actions.py`); `novalake_ops` runs them on the host and records the outcome as run tags; promotion needs the source's latest run to have passed at the promoted commit (`novalake/commit`); the platform's location loads `main`'s worktree (`infra/dagster/code_location.py`), and evaluation runs execute the checkout. Details: the phase 6.2 addendum to ADR-024.

### Phase 6.3 - Development from the console

- "Edit" links into the person's editor (`vscode://`), at the file and line that own a detail, in the chosen environment's worktree, with the files that change together from `governance/framework.yaml`.
- A SQL page: one read-only `SELECT` through the `query` read tool on the chosen environment.

Result (2026-12-07): done. The read tool `locate_source` gives the files and lines of a table, a check, or a measure, with the change policy; the console links each to the person's editor (`vscode://`) in a feature's worktree or the project checkout (environment worktrees are not edited), with the host paths `run_job up` passes. The SQL page runs the `query` read tool on the chosen environment. Details: the phase 6.3 addendum to ADR-024.

### Phase 6.4 - Visual pass

With the `frontend-design` and `dataviz` skills, and a design review of the rendered pages on phone and desktop:

- charts where the console shows only numbers: a measure by period, row counts and freshness over time, run durations (read tools that return history come first);
- a run as a timeline of its steps by layer;
- a lineage graph one step up and down on the data asset page;
- runs that update while they run (htmx polling or server-sent events);
- a command palette (Ctrl+K) and a dark theme.

Result (2026-12-07): done. New history in the read tools first (`get_table_history`, step timings in `get_run_status`, direct neighbors in `get_lineage`); charts rendered on the server as data (`platform_console/charts.py`) with a table view each; a run's timeline; a one-step lineage graph; the runs pages update every 5 seconds while a run runs; a command palette and a dark theme. The palette was validated for color vision deficiencies on both themes, and the pages reviewed on a phone and a desktop. Details: the phase 6.4 addendum to ADR-024.

### Phase 6.5 - Framework and documentation

- Item type `environments` (L4) and change type `new_console_action` (L4) in `governance/framework.yaml`; `docs/framework.md` regenerated.
- `CLAUDE.md`: environments, features, and promotion replace "only the `catalog/main` asset merges into `main`".
- `docs/evolution.md`, the Module 11 architecture document, and the D2 diagrams.

Result (2026-12-08): done. The item types and change types were in place since phases 6.1 and 6.2 (`environments`, `console_actions`, `platform_operations`, `environment_change`, `new_console_action`), and so was `CLAUDE.md`. This phase brought the Module 11 architecture document up to date (environments, actions, development, charts, guarantees and limits, and the demo from a feature to production), `docs/evolution.md`, the roadmap, and the D2 diagrams (the environments file, the `novalake_ops` location, and the console's actions; earlier modules fade them).

## Definition of Done

A scripted demo through the console, without ports:

1. Choose `dev`, create the feature `feature/x`, and open the job it changes in the editor from its data asset page.
2. Change the job, run the pipeline on the feature, and follow its checks and data in the console.
3. Open the promotion pull request into `dev`; after the merge, run `dev`, then promote to `uat` and to `main`, each environment publishing only after its run passed.
4. Show that `main` data changed only after the `main` run, and that Marquez, Cube, and the console show each environment's own state.
5. Every action of the demo appears in Dagster as a recorded run.

ADR-024 accepted, and the CI tests pass.

Result (2026-12-08): met, through the console at `novalake.localhost`. The feature `feature/demo-revenue` documented `build_daily_revenue`. Its run published to the feature with 106 checks passed. The console then opened three promotion pull requests, which a person merged: the feature into `dev`, `dev` into `uat`, and `uat` into `main` (juanchess98/nova-lake-platform#42, #43, #44). After each merge, the console ran the target environment, and each run published with 106 checks passed in about four minutes. In Nessie, `main` stayed at the same commit through the feature, `dev`, and `uat` runs, and moved only when `main`'s own run merged. Marquez recorded each environment's jobs in its own namespace (`novalake`, `novalake-uat`, `novalake-dev`, `novalake-feature-demo-revenue`). Measure pages read each environment and label its values as previews outside production. Every action, the promotions included, is a `novalake_ops` run in Dagster, tagged with its target and result. The demo found two console bugs, both fixed with tests: a breadcrumb without a page rendered `href="None"`, and run pages said `main` for runs of other environments.

## Risks

- **A component that keeps reading `main`** shows the wrong environment's facts. Mitigation: a test lists every read path and requires an environment, and the console always shows which environment a page reads.
- **Storage growth**: each environment rebuilds its tables. Mitigation: measured in the spike; garbage collection if needed.
- **Actions on an unauthenticated console**: acceptable only while the platform is local and single-user. Remote use needs authentication first.
- **Scope**: phase 6 is as large as a module. Phases 6.1 and 6.2 deliver the development practice; phases 6.3 and 6.4 can ship separately.
