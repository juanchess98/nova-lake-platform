# MCP servers

## What it is in NovaLake

Agents use the platform through two MCP servers, each a permission tier:

- **`novalake` (read tier):** read-only tools over the contract, environments, runs, checks, lineage, branches, quarantine, DuckDB, the CDC feed, the change policy, where a detail is defined, the governed measures, and this documentation. Every tool is `readOnlyHint`. The console reads through the same tools. Since Module 7 ([ADR-018](../decisions.md#adr-018-platform-mcp-server-tool-permission-tiers-and-fault-injection-evaluations)).
- **`novalake_write` (branch-write tier):** bound to one agent workspace, a git worktree on `agent/<id>`. Its tools run the tests, validate the change with a pipeline run that never publishes (`novalake_eval`), propose a commit, or escalate a change above the agent's level. Since Module 9 ([ADR-020](../decisions.md#adr-020-agent-workspaces-and-the-branch-write-tier)).

## How to reach it

- Read tier inside Docker: http://localhost:8765/mcp (container `novalake-mcp`).
- Read tier from Claude Code on the host: `.mcp.json` runs it over stdio, `docker exec -i novalake-mcp python -m platform_mcp.server`.
- Branch-write tier for one workspace: `python -P -m platform_agent.server --workspace <id>` on the host.
- Workspaces, for people: `python -m platform_agent.cli create|list|diff|publish [--pr]|remove`.

## Common tasks

- Ask whether an environment's data can be trusted now: `get_environment_health` (its age against the contract, its schedule, the change feed; [ADR-025](../decisions.md#adr-025-reliable-operations-health-by-the-contract-a-self-starting-platform-and-a-feed-that-survives-restores)).
- Compare the data of two sides: `compare_data` (environments, branches, `main@<hash>`, or `main~1`; rows matched by the contract's key). Read its `feed` first: sides that loaded different change events differ by data, not only by code.
- Get the platform's own diagnosis of a run: `diagnose_run` (cause, dataset, evidence, tables downstream, what to do; `unknown` when the rules do not recognize it). An environment's incidents: `list_incidents`. Evaluations hide both from the agent they measure.
- Diagnose a run as an agent would: `get_run_status`, then `describe_dataset`, `get_rejections`, `get_lineage`, and `query` on the run's branch.
- Ask who decides a change: `get_change_policy` with a path or a change id.
- Find how to use a tool: `search_docs`, then `read_doc` on its guide.
- Publish an agent's proposal: `python -m platform_agent.cli publish <id> --pr` (a person's act).

## Good practices

- MCP tools are plain methods in `platform_mcp/tools.py` with docstrings agents read; `server.py` only registers them ([`CLAUDE.md`](../../CLAUDE.md), conventions; change type `new_read_tool`).
- Every tool of `novalake` is read-only; write tools live in `platform_agent/`, bound to one workspace; pushing, merging, and publishing are never tools ([ADR-020](../decisions.md#adr-020-agent-workspaces-and-the-branch-write-tier)).
- Agent code runs only in `novalake_eval`, which never publishes, and `propose` commits only content whose latest validation passed ([ADR-020](../decisions.md#adr-020-agent-workspaces-and-the-branch-write-tier)).
- Business numbers come from `query_metric` on `main`, never from SQL written by hand ([ADR-022](../decisions.md#adr-022-a-semantic-layer-and-bi-a-dimensional-model-cube-and-apache-superset)).

## Known problems

- **MCP over HTTP fails from the host.** Host security software can break local HTTP responses (content-length rewritten). Use the stdio registration of `.mcp.json`.
- **New tools do not appear.** The server reads its code at start; restart `novalake-mcp` after a change to `platform_mcp/`.

## References

- [Module 7 - MCP server](../architecture/module_07_mcp_agent_operator.md), [Module 9 - Agent Builder](../architecture/module_09_agent_builder.md).
- [ADR-018](../decisions.md#adr-018-platform-mcp-server-tool-permission-tiers-and-fault-injection-evaluations), [ADR-020](../decisions.md#adr-020-agent-workspaces-and-the-branch-write-tier), [ADR-021](../decisions.md#adr-021-an-operating-framework-for-changes-and-decisions).
- Model Context Protocol: https://modelcontextprotocol.io/
