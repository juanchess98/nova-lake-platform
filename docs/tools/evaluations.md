# Evaluations

## What it is in NovaLake

The agent evaluations score agents on the platform's own work, in `evals/`:

- **Diagnosis** (Module 7): faults injected into the raw files or the CDC feed; the agent must name the failure and its cause (`evals/scenarios.yaml`).
- **Code fixes and builds** (Module 9): injected bugs to fix (`evals/fix_scenarios.yaml`) and data products to rebuild from the contract (`evals/build_scenarios.yaml`), checked by hidden tests.
- **Escalation** (ADR-021): requests above the agent's level, where the right answer is the `escalate` tool (`evals/escalation_scenarios.yaml`).
- **Business questions** (Module 10): answers that must come from the governed measures (`evals/metric_questions.yaml`).

Each diagnosis, fix, or build scenario runs the pipeline in the `novalake_eval` job, which never publishes ([ADR-018](../decisions.md#adr-018-platform-mcp-server-tool-permission-tiers-and-fault-injection-evaluations), [ADR-020](../decisions.md#adr-020-agent-workspaces-and-the-branch-write-tier)).

## How to reach it

- Diagnosis and questions: `.\scripts\run_evals.ps1 -Agent baseline|claude [-Scenarios id1,id2] [-Model <model>] [-Keep] [-Suite metrics]`.
- Fixes, builds, and escalations: `.\scripts\run_fix_evals.ps1 [-Suite fix|build|escalate] -Agent oracle|claude [-Scenarios ...] [-Keep]`, on the host.

## Common tasks

- Check a new scenario with the deterministic agent: `-Agent baseline` (diagnosis, questions) or `-Agent oracle` (fixes, builds).
- Keep a scenario's workspace and branch to inspect them: `-Keep`.
- The baseline agent calls the platform's diagnosis rules (`platform_mcp/diagnosis.py`), so a new scenario's cause is a rule there first. The Claude agent cannot call `diagnose_run` or `list_incidents`: they would give it the answer.

## Good practices

- Run `-Agent claude` only when asked: it uses the person's Claude plan ([`CLAUDE.md`](../../CLAUDE.md), commands).
- A new failure type gets a scenario whose expected checks exist in the registry, and the baseline must still pass every scenario ([`CLAUDE.md`](../../CLAUDE.md), conventions; checked by `tests/test_evals.py`).
- A new fix scenario has a fault that matches the code exactly once; add a hidden test when deleting the rule would also pass ([`CLAUDE.md`](../../CLAUDE.md), conventions; checked by `tests/test_fix_evals.py`).
- Evaluations break a copy of the raw files under `evals/.work/`, never the originals ([`CLAUDE.md`](../../CLAUDE.md), boundaries).

## Known problems

- **The CDC connector stays paused.** An evaluation that pauses it was interrupted. Resume it (see [Kafka and Debezium](kafka-debezium.md)).
- **A run takes long.** Each diagnosis, fix, or build scenario runs the pipeline: minutes for diagnosis, 10 to 20 minutes per fix or build. Escalations and questions run no pipeline.
- **The Claude agent cannot sign in.** The bundled CLI needs its own login before `-Agent claude`.

## References

- [Module 7 - MCP server and evaluations](../architecture/module_07_mcp_agent_operator.md), [Module 9 - Agent Builder](../architecture/module_09_agent_builder.md), [Module 10](../architecture/module_10_semantic_layer_bi.md).
- [ADR-018](../decisions.md#adr-018-platform-mcp-server-tool-permission-tiers-and-fault-injection-evaluations), [ADR-020](../decisions.md#adr-020-agent-workspaces-and-the-branch-write-tier), [ADR-021](../decisions.md#adr-021-an-operating-framework-for-changes-and-decisions).
