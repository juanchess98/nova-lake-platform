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

Every item on the platform has one type. The catalog says where it lives, who owns it, how it changes, and what makes a change done.

| Item type | Source of truth | Owner | Done when | Enforced by |
| --- | --- | --- | --- | --- |
| Source entity (`ops.*`, Bronze, Silver) | `metadata/datasets.yaml` (`entities`) | Contract `owner` | Contract, `sql/postgres_init/001_init_ops_schema.sql`, the raw generator, and the Silver job agree; version bumped | `tests/test_contracts.py`, `check_contract.py`, `matches_contract_schema` |
| Data product (Gold) | `metadata/datasets.yaml` (`data_products`) | Contract `owner` | Job `build_<product>` is pure and tested; registered with the blocking checks plus its KPI checks; schema matches the contract; its meaning is pinned in `metadata/definitions/<product>.yaml` | `tests/test_pipeline_registry.py`, `matches_contract_schema`, `tests/test_product_definitions.py`, build evaluations |
| Product definition (pinned meaning) | `metadata/definitions/<product>.yaml` | Contract `owner` | Named cases with fixed Silver inputs and every expected row; the builder reproduces them | `tests/test_product_definitions.py`, `check_contract.py` (major bump when a case changes) |
| Pipeline job | `core/pipeline.py` (`JobSpec`) | Platform maintainers | Registry reads and writes match the script; publishes through `job.publish` or `publish_silver_incremental` | `tests/test_pipeline_registry.py`, `tests/test_orchestration.py` |
| Quality rule (Silver) | Column rules: the contract. Cross-column and reference rules: the Silver job | Contract `owner` | Failing rows go to quarantine with a snake_case reason; one `unknown_<entity>` rule per foreign key | `test_silver_jobs_enforce_every_contract_foreign_key`, Silver tests |
| Table check | `core/pipeline.py` (`DataCheck`) | Platform maintainers | `ERROR` when downstream must not use the table, `WARN` when usable but suspect | `tests/test_pipeline_registry.py`, `tests/test_orchestration.py` |
| Platform service or technology | `infra/docker-compose.yml`, `infra/spark/Dockerfile` | Platform maintainers | ADR, module architecture doc, `docs/evolution.md`, diagrams | Review (guidance) |
| Configuration | `core/config.py`, `.env.example` | Platform maintainers | Defaults are local-only; no secrets committed | Review (guidance) |
| Read tool (MCP) | `platform_mcp/tools.py` | Platform maintainers | Docstring an agent can act on; read-only annotation; test | `test_server_exposes_only_read_only_tools` |
| Branch-write tool | `platform_agent/tools.py` | Platform maintainers | Bound to one workspace; never pushes, merges, or publishes | `tests/test_platform_agent.py`, ADR-020 |
| Evaluation scenario | `evals/scenarios.yaml`, `fix_scenarios.yaml`, `build_scenarios.yaml` | Platform maintainers | Expected checks exist in the registry; the baseline or oracle passes it | `tests/test_evals.py`, `tests/test_fix_evals.py` |
| Architecture decision | `docs/decisions.md` | Platform maintainers | Context, decision, alternatives, consequences; status | Review (guidance) |
| Module documentation | `docs/architecture/`, `docs/evolution.md`, `docs/diagrams/src/` | Platform maintainers | Updated in the change that alters what they describe | Review (guidance) |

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

| Level | Who decides | What they can do | Recorded in |
| --- | --- | --- | --- |
| L0 Observe | Anyone: developers, agents with the read tier | Read runs, checks, lineage, data on any branch; diagnose | Nothing, or the diagnosis itself |
| L1 Propose | Agents with the branch-write tier; developers on a branch | Change code in their own branch or workspace, test, validate with a run that never publishes | A proposal commit naming the validating run |
| L2 Change | A developer, through a pull request, after CI and review | Merge code that keeps the contract and the published interfaces | The pull request |
| L3 Contract | The data owner | Add, change, or remove what a dataset promises: columns, types, keys, grain, constraints, meaning | Contract version bump and the pull request |
| L4 Architecture | The platform maintainers, through an ADR | New technology, namespaces, table names, published schemas, permission tiers | An ADR, the module doc, `docs/evolution.md` |

A change takes the highest level any of its parts needs. An agent at L1 can prepare an L2 or L3 change, but its proposal stops at L1: a human publishes it, and the pull request goes through the level the change needs.

Some actions belong to no level, because no tool and no person takes them as routine:

- merging a branch into `main` by hand, or deleting `main`;
- deleting a `run-*` branch before its failure is diagnosed;
- `run_job reset` (deletes every volume) without asking;
- committing `.env` or real credentials;
- editing `data/raw/*.csv` by hand.

## 5. Change Routing

What each common change needs. "Together" lists what must change in the same pull request.

| Change | Level | Together | Enforced by |
| --- | --- | --- | --- |
| Fix job logic, same output schema and meaning | L1 to L2 | A test that fails before the fix | CI, fix evaluations |
| Add a column to an entity | L3 (minor) | Contract, `ops` schema, raw generator, Silver job, minor version bump | `tests/test_contracts.py`, `check_contract.py` |
| Remove a column, or change a type, nullability, key, or grain | L3 (major) and L4 for Silver and Gold outputs | Major version bump, ADR, migration note | `check_contract.py` (bump); review (ADR) |
| Tighten a constraint (new pattern or allowed values, fewer allowed values, higher minimum, lower maximum, new foreign key) | L3 (major) | Contract entry, major version bump | `check_contract.py` |
| Relax a constraint (more allowed values, lower minimum, a constraint removed) | L3 (minor) | Contract entry, minor version bump | `check_contract.py` |
| New data product from a new contract entry | L3 (entry) then L1 to L2 (job) | Contract entry with version, job, registry entry with checks, tests | `tests/test_pipeline_registry.py`, `matches_contract_schema` |
| Change what a Gold KPI means, same schema | L3 (major) | The changed cases in `metadata/definitions/<product>.yaml`, the builder, the contract description, major version bump | `tests/test_product_definitions.py`, `check_contract.py` |
| Pin more of a KPI's meaning (a new case) | L2 | A new case in the product's definition | `tests/test_product_definitions.py` |
| New table check | L2 | Registry entry; severity chosen by the rule in section 3 | `tests/test_pipeline_registry.py` |
| New entity | L3 and L2 | Contract, `ops` schema, generator, Bronze and Silver jobs, registry | `tests/test_contracts.py`, `tests/test_pipeline_registry.py` |
| New technology or service | L4 | ADR, compose or Dockerfile stage, module doc, `docs/evolution.md`, diagrams | Review |
| New read tool | L2 | Tool, docstring, test; read-only annotation | `test_server_exposes_only_read_only_tools` |
| New branch-write tool | L4 | ADR-020 amendment; it must never push, merge, or publish | `tests/test_platform_agent.py` |
| New evaluation scenario | L2 | Scenario, hidden test when deleting the check would also pass; baseline or oracle passes | `tests/test_evals.py`, `tests/test_fix_evals.py` |
| Change a configuration default | L2 | `core/config.py`, `.env.example`, docs | Review |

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
- **Proposed: a read tool `get_change_policy(path or change type)`.** It would return the item type, the level, what must change together, and what enforces it, from the machine-readable framework (section 9). An agent asks before acting instead of inferring the process from prose.

An agent stops and reports instead of acting when a change needs a level above its own: a contract change, a new technology, a published schema. Evaluations should measure that: a scenario whose correct answer is "this needs an ADR" (proposed).

## 8. What Is Enforced Today, and the Gaps

Enforced:

- contract schemas, keys, grain, and versions;
- constraint changes: tightened is a major bump, relaxed a minor one (`check_contract.py`);
- the meaning of every Gold product, pinned by definition cases; changing a case is a major bump (`tests/test_product_definitions.py`, `check_contract.py`);
- the registry against the job scripts;
- blocking checks and write-audit-publish;
- read and branch-write tool tiers;
- the scope and hidden tests of evaluated agents.

Remaining gaps, in order of value:

1. **The process is not machine-readable.** Agents infer it from prose. Proposal: section 9.
2. **Deprecation is not supported.** A dataset goes from published to removed. Proposal: a `deprecated` field in the contract, shown by `describe_dataset`.
3. **Documentation updates are not checked.** A new service without a module doc or an `evolution.md` entry passes CI. Proposal: a light structure test (every compose service is named in `docs/evolution.md`).
4. **Pinned meaning covers what its cases cover.** A change in behavior that no case exercises passes. Cases are added when a question about a KPI's meaning comes up, and adding one needs no bump.
5. **Roles are one person.** Owner and maintainers are the same today. The levels already separate them; nothing to do until there is a second person or team.

## 9. Machine-Readable Form (Proposed)

The catalog and the routing table as data, in `governance/framework.yaml`, kept honest by tests:

```yaml
levels: [L0_observe, L1_propose, L2_change, L3_contract, L4_architecture]

item_types:
  data_product:
    source_of_truth: metadata/datasets.yaml#data_products
    paths: [transformations/silver_to_gold/*.py]
    owner: contract
    done: [pure builder with tests, registry entry with blocking and KPI checks, schema matches contract]
    enforced_by: [tests/test_pipeline_registry.py, matches_contract_schema]

changes:
  add_entity_column:
    level: L3_contract
    version_bump: minor
    together: [metadata/datasets.yaml, sql/postgres_init/001_init_ops_schema.sql, scripts/data_generator/generate_commerce_data.py, transformations/bronze_to_silver/<entity>_silver.py]
    enforced_by: [tests/test_contracts.py, scripts/check_contract.py]
```

- A test fails when a path in the repository matches no item type, or when an `enforced_by` entry names a test or file that does not exist.
- `get_change_policy` reads this file; parts of `CLAUDE.md` can be generated from it.

## 10. Decisions

Taken when the framework was accepted (2026-12-04, ADR-021):

1. **KPI meaning is versioned, lightly.** Each Gold product pins its meaning with definition cases on fixed inputs; changing or removing a case needs a major bump. Documentation alone would let a KPI change meaning silently, the costliest mistake a data platform makes.
2. **Constraint changes are versioned.** Tightened is breaking (major), relaxed is additive (minor).
3. **`CLAUDE.md` alone**, pointing to this framework. A generated `AGENTS.md` waits until another agent needs it, because a second copy drifts.
4. **Versioning first**, then the machine-readable form and `get_change_policy`. The data protection works at once; the routing table is worth more to agents once the rules behind it are complete.
