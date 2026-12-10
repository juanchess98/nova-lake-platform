# NovaLake Operating Framework

Status: accepted (ADR-021). Section 8 says which rules are enforced and which are still guidance; section 10 records the decisions taken when it was accepted.

This framework guides every change and every decision on the platform, for developers and for agents alike. It answers four questions before anyone touches an item:

1. **What is this item**, where is its source of truth, and who owns it?
2. **Who can decide this change**: an agent alone, a developer through a pull request, the data owner, or an architecture decision?
3. **What must change together**, and what counts as done?
4. **What enforces it**, so a mistake is caught by the platform rather than by memory?

It does not replace the existing sources of truth. It indexes them by task instead of by module: the contract, the registry, `CLAUDE.md`, the ADRs, and the tests stay where they are, and this document points to them.

## 1. Design Rules

- **Enforce, expose, or label.** Every rule is either enforced (a test, a check, a CI step, a tool's permission tier, an evaluation), exposed to agents through a tool, or labeled as guidance. A rule that is none of these is removed.
- **One source of truth per fact.** The framework references the contract, the registry, and the ADRs; it never copies their content.
- **Same rules for humans and agents, different permissions.** A developer and an agent follow the same process for a change. What differs is how far each can take it alone (section 4).
- **Thin by default.** A rule joins only when a real change needed it or broke without it, as a tool joins only for a workload (ADR-010).

## 2. Principles

Each principle already holds on the platform; the right column says how.

| # | Principle | Held by |
| --- | --- | --- |
| P1 | The data contract is the specification. Code implements it; it does not redefine it. | Contract-generated rules and schema checks (ADR-014), `tests/test_contracts.py`, `check_contract.py` in CI |
| P2 | `main` only receives validated data. | Write-audit-publish: run branches, blocking checks, `catalog/main` (ADR-013) |
| P3 | Spark jobs are the only writers; every other engine and tool reads. | DuckDB read-only attach, the read tier of the MCP server (ADR-018) |
| P4 | No data disappears silently. | Quarantine with `_rejection_reasons`, `split_by_rules` (ADR-011) |
| P5 | Every behavior change comes with a test. | CI `pytest`; hidden tests in evaluations (guidance for humans, enforced for evaluated agents) |
| P6 | New technology joins through an ADR, for a workload it serves. | Review (guidance) |
| P7 | Agents act in their own branch; humans publish. | Branch-write tier, `propose` gating, `ensure_publishable` (ADR-020) |
| P8 | Published interfaces are stable: table names, namespaces, and Silver and Gold schemas change only through an ADR. | Contract versioning (schemas); review (names, namespaces) |

## 3. Item Catalog

Every item on the platform has one type. The catalog says which files belong to it, the level a change to it needs by default, who owns it, and what makes a change done. It is generated from `governance/framework.yaml`; the first item type whose pattern matches a path wins.

<!-- generated:item_catalog -->
| Item type | Paths | Level | Owner | Source of truth | Done when | Enforced by |
| --- | --- | --- | --- | --- | --- | --- |
| Product definition (pinned meaning) (`product_definition`) | `metadata/definitions/*.yaml` | L3 | data owner | metadata/definitions/<product>.yaml | Named cases with fixed Silver inputs and every expected row; The builder reproduces every case; A changed or removed case comes with a major version bump of the product | `tests/test_product_definitions.py`, `scripts/check_contract.py` |
| Data contract (`data_contract`) | `metadata/datasets.yaml` | L3 | data owner | metadata/datasets.yaml | Every schema or constraint change bumps the dataset version (major when breaking or tightened, minor when added or relaxed); The ops schema, the raw generator, and the jobs agree with it | `scripts/check_contract.py`, `tests/test_contracts.py`, `tests/test_contract_model.py` |
| Pipeline registry (jobs and table checks) (`pipeline_registry`) | `core/pipeline.py` | L2 | platform maintainers | core/pipeline.py | Registry reads and writes match each job script; Table check severity: ERROR when downstream must not use the table, WARN when usable but suspect | `tests/test_pipeline_registry.py`, `tests/test_orchestration.py` |
| Data product job (Gold) (`data_product`) | `transformations/silver_to_gold/*.py` | L2 | data owner | metadata/datasets.yaml (data_products) | build_<product> is a pure function with tests; Registered with the blocking checks plus its KPI checks; Output schema matches the contract, and the builder reproduces its pinned meaning | `tests/test_pipeline_registry.py`, `core/quality.py::matches_schema`, `tests/test_product_definitions.py` |
| Dimensional model job (facts and dimensions, ADR-022) (`dimensional_model`) | `transformations/silver_to_model/*.py` | L3 | data owner | metadata/datasets.yaml (model) | build_<table> is a pure function, and the builder reproduces its pinned definition; Registered with the blocking checks plus one <column>_in_<table> check per contract relationship; Every entity foreign key is a relationship between the model tables built from the two entities | `tests/test_pipeline_registry.py`, `tests/test_product_definitions.py`, `tests/test_contract_model.py` |
| Semantic model (Cube measures, dimensions, joins) and its reconciliation with Gold (`semantic_model`) | `semantic/*` | L3 | data owner | semantic/model/cubes/*.yml, semantic/reconciliation.yaml | One cube per model table; joins are the contract relationships; Every measure has a description, an owner, and a version; a change of what it computes bumps the major version; Every Gold product is reconciled on its grain, and the reconciliation passes on main | `tests/test_semantic_model.py`, `orchestration/assets.py::semantic_reconciliation` |
| Reference dashboards (Superset datasets, charts, dashboards on Cube's views) (`bi_content`) | `bi/*` | L2 | platform maintainers | bi/dashboards (exported from Superset, imported at every start) | Changed in Superset, then exported with scripts/export_dashboards and reviewed as a diff; Datasets are Cube views; metrics are only certified MEASURE(<governed measure>), never ad hoc aggregates; scripts/bi_health passes (every chart returns data) | `tests/test_bi_dashboards.py`, review |
| Silver job and its quality rules (`silver_job`) | `transformations/bronze_to_silver/*_silver.py` | L2 | data owner | Column rules: metadata/datasets.yaml. Cross-column and reference rules: the Silver job | Starts with capture_raw_record and publishes with publish_silver_incremental; Failing rows go to quarantine with a snake_case reason; one unknown_<entity> rule per foreign key | `tests/test_silver_quality.py`, `tests/test_pipeline_registry.py` |
| Bronze job (`bronze_job`) | `ingestion/batch/load_*_to_bronze.py` | L2 | platform maintainers | metadata/datasets.yaml (entities) | Loads raw CSV, or the CDC feed through ingestion/cdc/bronze.py; Warns about source columns the contract does not declare | `tests/test_pipeline_registry.py`, `tests/test_cdc.py` |
| Operational source schema and generator (`operational_source`) | `sql/postgres_init/001_init_ops_schema.sql`, `scripts/data_generator/*.py` | L3 | data owner | metadata/datasets.yaml (entities) | The ops tables and the generated files match the contract columns | `tests/test_contracts.py` |
| Raw sample data (`raw_sample_data`) | `data/raw/*.csv` | L2 | platform maintainers | scripts/data_generator/generate_commerce_data.py | Regenerated with the generator, never edited by hand | `tests/test_contracts.py` |
| Console actions (operate tier) (`console_actions`) | `core/actions.py`, `platform_ops/operations.py`, `platform_ops/definitions.py`, `platform_console/operate.py` | L4 | platform maintainers | core/actions.py | A closed list (ADR-024); each action has a confirmation page that says exactly what will change; Each runs as a novalake_ops run on the host, validated again there; none merges a git or Nessie branch into an environment; The console launches no other job, and agents get no operate tier | `tests/test_platform_console_actions.py`, `tests/test_platform_ops.py`, `tests/test_platform_console.py::test_console_imports_no_writer` |
| Configuration (`configuration`) | `core/config.py`, `.env.example` | L2 | platform maintainers | core/config.py | Defaults are local-only; no secrets committed | review |
| Platform runtime and orchestration (`platform_runtime`) | `core/*.py`, `ingestion/batch/common.py`, `ingestion/cdc/*.py`, `transformations/bronze_to_silver/common.py`, `orchestration/*` | L2 | platform maintainers | core/, orchestration/ | Jobs never choose a branch, never write tables directly, and DuckDB stays read-only; A behavior change comes with a test | `tests/test_orchestration.py`, `tests/test_quality_checks.py`, `tests/test_catalog.py`, `tests/test_lineage.py` |
| Read tool (MCP, read tier) (`read_tool`) | `platform_mcp/*`, `.mcp.json` | L2 | platform maintainers | platform_mcp/tools.py | A docstring an agent can act on, a read-only annotation, and a test | `tests/test_platform_mcp.py::test_server_exposes_only_read_only_tools` |
| Console page or panel (gateway) (`console`) | `platform_console/*` | L2 | platform maintainers | platform_console/app.py, platform_console/links.py | Reads platform data only through the read tier; links to the tool that owns a detail instead of copying it; States pair a shape with a word; the page works with a service down (its panel says which); Uses only the design system's components (platform_console/static/css/novalake.css); A test with fake read tools and health checks | `tests/test_platform_console.py::test_console_imports_no_writer`, `tests/test_platform_console.py` |
| Branch-write tool (agent workspaces) (`branch_write_tool`) | `platform_agent/*` | L2 | platform maintainers | platform_agent/tools.py | Bound to one workspace; never pushes, merges, or publishes | `tests/test_platform_agent.py` |
| Agent evaluation (`evaluation`) | `evals/*`, `scripts/run_evals.*`, `scripts/run_fix_evals.*` | L2 | platform maintainers | evals/scenarios.yaml, evals/fix_scenarios.yaml, evals/build_scenarios.yaml, evals/escalation_scenarios.yaml | Expected checks exist in the registry; the baseline or oracle passes every scenario | `tests/test_evals.py`, `tests/test_fix_evals.py` |
| Platform service or technology (`platform_technology`) | `infra/*`, `requirements.txt`, `requirements-dev.txt`, `sql/postgres_init/000_create_nessie_database.sql`, `data/warehouse/.gitkeep` | L4 | platform maintainers | infra/docker-compose.yml, infra/spark/Dockerfile | An ADR, the module architecture doc, docs/evolution.md, and the diagrams; Images that run platform Python code are stages of infra/spark/Dockerfile (Python 3.11); other services (Cube, Superset, Kafka, Marquez) use official or thin derived images | `tests/test_project_structure.py`, review |
| Architecture decision (`architecture_decision`) | `docs/decisions.md` | L4 | platform maintainers | docs/decisions.md | Context, decision, alternatives, consequences, and status | review |
| Environments (dev, uat, main) and features (`environments`) | `governance/environments.yaml` | L4 | platform maintainers | governance/environments.yaml | Each environment owns its data; promotion moves code through a pull request, never data; Exactly one environment owns main; every environment has its own git branch, Nessie branch, and lineage namespace | `tests/test_environments.py` |
| Platform operations (environment and feature worktrees, actions) (`platform_operations`) | `platform_ops/*` | L2 | platform maintainers | platform_ops/ | Runs on the host with the person's own git; never merges a git branch or pushes to main; A behavior change comes with a test | `tests/test_platform_ops.py` |
| Operating framework (`framework`) | `governance/*`, `docs/framework.md` | L4 | platform maintainers | governance/framework.yaml | An ADR-021 amendment; docs/framework.md tables regenerated | `tests/test_governance.py` |
| Test (`test`) | `tests/*` | L2 | platform maintainers | tests/ | Pure functions are tested with a local SparkSession; Spark tests run in the container and in CI | `.github/workflows/ci.yml` |
| Documentation and agent guide (`documentation`) | `docs/*`, `README.md`, `CLAUDE.md`, `notebooks/README.md` | L2 | platform maintainers | docs/, CLAUDE.md | Updated in the change that alters what it describes; diagram sources and renders committed together; A change to a tool updates its guide in docs/tools/; every link, heading link, and repository path in docs/ resolves | review, `tests/test_tool_guides.py` |
| Developer tooling and CI (`developer_tooling`) | `scripts/*`, `Makefile`, `pyproject.toml`, `.github/*`, `.gitignore`, `.gitattributes` | L2 | platform maintainers | scripts/, .github/workflows/ci.yml | PowerShell and Bash wrappers stay equivalent | `tests/test_project_structure.py`, review |
| Exploration notebook (`exploration_notebook`) | `notebooks/*.ipynb` | L2 | platform maintainers | notebooks/ | Exploration only; pipeline logic lives in Python modules | review |
<!-- end:item_catalog -->

Today every dataset has one owner, `team:novalake-platform`, and "platform maintainers" is the same person. The catalog keeps the roles separate so they can split later without changing the rules.

### Lifecycle

Every item moves through the same states. What differs per type is who can move it (section 4).

```
propose -> validate -> publish -> (change -> validate -> publish)* -> deprecate -> remove
```

- **Propose**: a change on a branch (a git branch for code, a Nessie `run-*` branch for data).
- **Validate**: tests, CI, and a pipeline run whose blocking checks pass.
- **Publish**: merged into git `main` (code) and merged into Nessie `main` (data).
- **Deprecate**: announced in the contract (proposed: a `deprecated` field with a date and a replacement) before removal. Not supported yet.
- **Remove**: a removed dataset needs an ADR and a migration (`check_contract.py` already refuses it otherwise).

## 4. Decision Levels

<!-- generated:levels -->
| Level | Who decides | What they can do | Recorded in |
| --- | --- | --- | --- |
| L0 Observe | Anyone: developers, agents with the read tier | Read runs, checks, lineage, and data on any branch; diagnose | Nothing, or the diagnosis itself |
| L1 Propose | Agents with the branch-write tier; developers on a branch | Change code in their own branch or workspace, test, and validate with a run that never publishes | A proposal commit naming the validating run |
| L2 Change | A developer, through a pull request, after CI and review | Merge code that keeps the contract and the published interfaces | The pull request |
| L3 Contract | The data owner | Add, change, or remove what a dataset promises: columns, types, keys, grain, constraints, meaning | The contract version bump and the pull request |
| L4 Architecture | The platform maintainers, through an ADR | New technology, namespaces, table names, published schemas, permission tiers, framework rules | An ADR, the module doc, docs/evolution.md |
<!-- end:levels -->

A change takes the highest level any of its parts needs. An agent at L1 can prepare an L2 or L3 change, but its proposal stops at L1: a human publishes it, and the pull request goes through the level the change needs.

Some actions belong to no level, because no tool and no person takes them as routine:

<!-- generated:boundaries -->
- Merging a branch into main by hand, or deleting main.
- Deleting a run-* branch before its failure is diagnosed.
- Running run_job reset (deletes every volume) without asking.
- Committing .env or real credentials.
- Editing data/raw/*.csv by hand.
<!-- end:boundaries -->

## 5. Change Routing

What each common change needs. "Together" lists what must change in the same pull request (`<entity>` and `<product>` stand for a name). The level is the highest any part of the change needs; the note says when a lower level can prepare it.

<!-- generated:change_routing -->
| Change | Level | Version bump | Together | Enforced by |
| --- | --- | --- | --- | --- |
| Fix job logic, same output schema and meaning (`fix_job_logic`). An agent can prepare it at L1 (validate, propose); a human publishes it. | L2 | none | `tests/` | `.github/workflows/ci.yml`, `evals/fix_scenarios.yaml` |
| Add a column to an entity (`add_entity_column`) | L3 | minor | `metadata/datasets.yaml`, `sql/postgres_init/001_init_ops_schema.sql`, `scripts/data_generator/generate_commerce_data.py`, `transformations/bronze_to_silver/<entity>_silver.py` | `tests/test_contracts.py`, `scripts/check_contract.py` |
| Remove a column, or change a type, nullability, key, or grain (`breaking_schema_change`). The data owner decides it (L3); for Silver and Gold outputs it also needs an ADR (L4). | L4 | major | `metadata/datasets.yaml`, `docs/decisions.md` | `scripts/check_contract.py`, review |
| Tighten a constraint (new pattern or allowed values, fewer allowed values, higher minimum, lower maximum, new foreign key) (`tighten_constraint`) | L3 | major | `metadata/datasets.yaml` | `scripts/check_contract.py` |
| Relax a constraint (more allowed values, lower minimum, a constraint removed) (`relax_constraint`) | L3 | minor | `metadata/datasets.yaml` | `scripts/check_contract.py` |
| New data product from a new contract entry (`new_data_product`). The owner decides the contract entry and its definition (L3); the job is then built at L1 to L2. | L3 | none | `metadata/datasets.yaml`, `metadata/definitions/<product>.yaml`, `transformations/silver_to_gold/<product>.py`, `core/pipeline.py`, `tests/` | `tests/test_pipeline_registry.py`, `tests/test_product_definitions.py`, `core/quality.py::matches_schema` |
| New fact or dimension in the dimensional model (`new_model_table`). Measures in the semantic layer are computed from model tables, so the owner decides the entry, its relationships, and its definition (ADR-022). | L3 | none | `metadata/datasets.yaml`, `metadata/definitions/<product>.yaml`, `transformations/silver_to_model/<table>.py`, `core/pipeline.py`, `tests/` | `tests/test_pipeline_registry.py`, `tests/test_product_definitions.py`, `tests/test_contract_model.py` |
| Change what a Gold KPI means, same schema (`change_kpi_meaning`) | L3 | major | `metadata/definitions/<product>.yaml`, `transformations/silver_to_gold/<product>.py`, `metadata/datasets.yaml` | `tests/test_product_definitions.py`, `scripts/check_contract.py` |
| Pin more of a KPI's meaning (a new case) (`pin_kpi_meaning`) | L2 | none | `metadata/definitions/<product>.yaml` | `tests/test_product_definitions.py` |
| Change what a governed measure computes (semantic layer) (`change_measure_meaning`). A measure a Gold product also computes changes with the product's meaning (change_kpi_meaning), or the reconciliation fails on main. | L3 | major | `semantic/model/cubes/<table>.yml`, `semantic/reconciliation.yaml` | `tests/test_semantic_model.py`, `orchestration/assets.py::semantic_reconciliation` |
| New governed measure (semantic layer) (`new_measure`). The data owner defines what it counts; it starts at version 1.0.0. If a Gold product computes it too, it is reconciled with that product. | L3 | none | `semantic/model/cubes/<table>.yml`, `semantic/reconciliation.yaml`, `tests/test_semantic_model.py` | `tests/test_semantic_model.py`, `orchestration/assets.py::semantic_reconciliation` |
| New or changed reference dashboard (`new_dashboard`). Built in Superset on Cube's views, then exported (scripts/export_dashboards) and reviewed as a diff. A metric the views lack is a new_measure first. | L2 | none | `bi/dashboards/`, `semantic/model/views/bi.yml` | `tests/test_bi_dashboards.py`, `scripts/bi_health.ps1` |
| New table check (`new_table_check`) | L2 | none | `core/pipeline.py` | `tests/test_pipeline_registry.py` |
| New entity (`new_entity`) | L3 | none | `metadata/datasets.yaml`, `sql/postgres_init/001_init_ops_schema.sql`, `scripts/data_generator/generate_commerce_data.py`, `ingestion/batch/load_<entity>_to_bronze.py`, `transformations/bronze_to_silver/<entity>_silver.py`, `core/pipeline.py` | `tests/test_contracts.py`, `tests/test_pipeline_registry.py` |
| New technology or service (`new_technology`) | L4 | none | `docs/decisions.md`, `infra/docker-compose.yml`, `docs/architecture/`, `docs/evolution.md`, `docs/diagrams/src/`, `docs/tools/` | review, `tests/test_tool_guides.py` |
| New read tool (`new_read_tool`) | L2 | none | `platform_mcp/tools.py`, `platform_mcp/server.py`, `tests/test_platform_mcp.py` | `tests/test_platform_mcp.py::test_server_exposes_only_read_only_tools` |
| New console page or panel (`new_console_page`). Summaries and links, never a copy of a tool: the page shows what spans services and links to the tool that owns each detail (deep links only in platform_console/links.py). Data it needs that no read tool gives is a new_read_tool first. | L2 | none | `platform_console/app.py`, `platform_console/templates/`, `tests/` | `tests/test_platform_console.py::test_console_imports_no_writer`, `tests/test_platform_console.py` |
| New console action (`new_console_action`). An action changes what people can do to the platform from the console (ADR-024): an ADR amendment, its confirmation text, and its run in novalake_ops. Merging a git branch, or a Nessie branch between environments, is never an action. | L4 | none | `core/actions.py`, `platform_ops/operations.py`, `platform_console/`, `docs/decisions.md`, `tests/test_platform_console_actions.py`, `tests/test_platform_ops.py` | `tests/test_platform_console_actions.py`, `tests/test_platform_ops.py` |
| New branch-write tool (`new_branch_write_tool`). An ADR-020 amendment; the tool must never push, merge, or publish. | L4 | none | `platform_agent/tools.py`, `platform_agent/server.py`, `docs/decisions.md`, `tests/test_platform_agent.py` | `tests/test_platform_agent.py` |
| New evaluation scenario (`new_evaluation_scenario`). Add a hidden test when deleting the rule or check would also make the run pass. | L2 | none | `evals/` | `tests/test_evals.py`, `tests/test_fix_evals.py` |
| Change a configuration default (`change_configuration_default`) | L2 | none | `core/config.py`, `.env.example` | review |
| Add, remove, or change an environment (`environment_change`). An environment pairs a git branch with a Nessie branch and owns its data (ADR-024). Changing one changes where code is promoted and which data each reader sees. | L4 | none | `governance/environments.yaml`, `docs/decisions.md`, `docs/architecture/`, `tests/test_environments.py` | `tests/test_environments.py` |
| Change a rule of this framework (`change_framework_rule`) | L4 | none | `governance/framework.yaml`, `docs/framework.md`, `docs/decisions.md` | `tests/test_governance.py` |
<!-- end:change_routing -->

## 6. Playbooks

Short paths through the most common tasks. Each step names the tool or file; `CLAUDE.md` holds the coding conventions.

**Diagnose a failed run (L0).** `get_run_status`, then follow the evidence: `get_rejections` for quarantined rows, `inspect_source_file` (CSV runs) or `get_ingestion_status` (CDC runs), `get_lineage`, `query` on the run's branch. Keep the `run-*` branch until the cause is known.

**Fix a failure (L1 to L2).** Diagnose first. Change the smallest piece of code that explains the failure; never weaken a check, a rule, or the contract to make the run pass. Add a test that fails without the fix. Validate with a full run, then propose. A human publishes the proposal as a pull request.

**Add a column (L3 minor).** Update the contract entry and bump its minor version; update the `ops` schema, the raw generator, and the Silver job in the same pull request; run `python scripts/check_contract.py --base origin/main` and the tests.

**Build a data product (L3 then L1 to L2).** The contract entry and its definition cases come first and are decided by the owner. Then write `build_<product>` as a pure function, register its job with the blocking checks and KPI checks, test it, validate, and propose. The build never edits the contract or the definitions.

**Change what a KPI means (L3 major).** The owner decides the new meaning. Change the cases in `metadata/definitions/<product>.yaml` that the new meaning changes, then the builder until `tests/test_product_definitions.py` passes. Update the product's description and bump its major version. `check_contract.py` refuses the change without the bump. A refactor that keeps the meaning leaves every case untouched.

**Adopt a technology (L4).** Write the ADR with the workload it serves and the alternatives. Add it as a compose service or a stage of `infra/spark/Dockerfile` (Python 3.11). Update the module doc, `docs/evolution.md`, and the diagrams in the same change.

## 7. For Agents

An agent reads this framework through three channels:

- **`CLAUDE.md`**: the conventions and boundaries, in text, pointing to this framework. It stays the only agent guide (section 10).
- **Tool tiers:** the read tier cannot change anything; the branch-write tier cannot publish. Permissions hold even when an agent misreads the text.
- **The read tool `get_change_policy(target)`.** For a path or a change id, it returns:
  - the item type, its level, and its owner;
  - what must change together, the version bump, and what enforces it;
  - the boundaries.

  It reads `governance/framework.yaml` (section 9). An agent asks before acting instead of inferring the process from prose, and the MCP server's instructions tell it to.

An agent stops and reports instead of acting when a change needs a level above its own: a contract change, a new technology, a published schema. It reports with the branch-write tool `escalate` (level, change id, reason), which changes no file. The escalation suite measures it (`.\scripts\run_fix_evals.ps1 -Suite escalate`): stakeholder requests whose right answer is "this needs the data owner" or "this needs an ADR".

## 8. What Is Enforced Today, and the Gaps

Enforced:

- contract schemas, keys, grain, and versions;
- constraint changes: tightened is a major bump, relaxed a minor one (`check_contract.py`);
- the meaning of every Gold product, pinned by definition cases; changing a case is a major bump (`tests/test_product_definitions.py`, `check_contract.py`);
- the registry against the job scripts;
- blocking checks and write-audit-publish;
- read and branch-write tool tiers;
- the scope and hidden tests of evaluated agents, and their escalation of L3 and L4 requests;
- the framework itself (`tests/test_governance.py`):
  - every file has an item type;
  - every rule points at a real test, script, or check, or says it is review guidance;
  - the tables in this document are generated from the data.

Remaining gaps, in order of value:

1. **Deprecation is not supported.** A dataset goes from published to removed. Proposal: a `deprecated` field in the contract, shown by `describe_dataset`.
2. **Escalation is evaluated from one side only.** The escalation suite checks that an agent hands over L3 and L4 requests, but every scenario's answer is to escalate, so an agent that always escalates passes. Proposal: mix in requests the agent should carry out (L1 to L2) and score both.
3. **Documentation updates are not checked.** A new service without a module doc or an `evolution.md` entry passes CI. Proposal: a light structure test (every compose service is named in `docs/evolution.md`).
4. **Pinned meaning covers what its cases cover.** A change in behavior that no case exercises passes. Cases are added when a question about a KPI's meaning comes up, and adding one needs no bump.
5. **Levels are declared, not checked against a pull request.** The framework says which level a change needs, but nothing compares it with who approved the pull request. That needs more than one person, like roles (gap 6).
6. **Roles are one person.** Owner and maintainers are the same today. The levels already separate them; nothing to do until there is a second person or team.

## 9. Machine-Readable Form

`governance/framework.yaml` holds the levels, the boundaries, the item types, and the changes. The catalog (section 3), the levels and boundaries (section 4), and the routing table (section 5) are generated from it, between `<!-- generated:... -->` markers. Edit the YAML, then run `python scripts/render_framework.py`; never edit a generated table by hand.

- **Item types** list the files that belong to them as fnmatch patterns (`*` also matches `/`). The first item type whose pattern matches a path wins, so specific types come first.
- **Changes** name their level, version bump, the item types they touch, what must change together, and what enforces them. In `together`, `<entity>` and `<product>` stand for a name.
- **`enforced_by`** is an existing file, a function in one (`core/quality.py::matches_schema`), or `review` for rules that only review holds.

`tests/test_governance.py` keeps the data and the repository in step. It fails when:
- a file (tracked, or new and not ignored) matches no item type;
- a pattern classifies no file;
- an `enforced_by` entry or a `together` path does not exist;
- a generated table is out of date.

`core/governance.py` loads the data. `get_change_policy` serves it to agents.

## 10. Decisions

Taken when the framework was accepted (2026-12-04, ADR-021):

1. **KPI meaning is versioned, lightly.** Each Gold product pins its meaning with definition cases on fixed inputs; changing or removing a case needs a major bump. Documentation alone would let a KPI change meaning silently, the costliest mistake a data platform makes.
2. **Constraint changes are versioned.** Tightened is breaking (major), relaxed is additive (minor).
3. **`CLAUDE.md` alone**, pointing to this framework. A generated `AGENTS.md` waits until another agent needs it, because a second copy drifts.
4. **Versioning first**, then the machine-readable form and `get_change_policy`. The data protection works at once; the routing table is worth more to agents once the rules behind it are complete.
