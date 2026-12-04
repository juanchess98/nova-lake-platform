# Module 9 - Agent Builder and Operator (Write Access)

Module 9 lets agents act on what they diagnose. An agent works in its own **workspace**: a git worktree of the platform on branch `agent/<id>`, outside the project checkout. It edits code there with its own file tools. A separate **branch-write MCP server** runs the workspace's tests, validates the change with a full pipeline run that is never published, and commits a validated change as a proposal. Pushing, opening a pull request, merging, and publishing data stay human. Rationale: ADR-020 in `docs/decisions.md`.

The module has two phases: (1) agent-proposed fixes for failed runs, which this document covers, and (2) agent-built data products from a contract specification.

## What Changed

| Area | Module 8 | Module 9 |
| --- | --- | --- |
| Agent access | read-only MCP tools (`novalake`) | plus `novalake_write` (tier `branch-write`), bound to one workspace |
| Where agents change code | nowhere | a git worktree on `agent/<id>`, outside the project |
| Pipeline runs of agent code | none | `novalake_eval` with the run tag `novalake/workspace=<id>`, never published |
| Proposals | none | a commit on `agent/<id>`, only after a passing validation of the same content |
| Publishing | humans | unchanged: `platform_agent.cli publish --pr` (human), merge on GitHub |
| Evaluations | diagnosis of eight faults | plus three code-fix scenarios, scored on validation, hidden tests, scope, and proposal |

## Components

```mermaid
flowchart LR
    human["Human<br/>platform_agent.cli"] -- "create / publish --pr / remove" --> ws
    agent["Agent<br/>(Claude Code: file tools only)"] -- "Read / Edit in its cwd" --> ws["Workspace<br/>../novalake-agent-workspaces/&lt;id&gt;<br/>branch agent/&lt;id&gt;"]
    agent -- "evidence" --> read["novalake MCP<br/>(read)"]
    agent -- "run_tests / validate / propose" --> write["novalake_write MCP<br/>(branch-write, host)"]
    write -- "docker exec pytest" --> dagster["Dagster container<br/>/opt/novalake-agents (ro)"]
    write -- "launch novalake_eval<br/>tag novalake/workspace" --> dagster
    dagster -- "spark-submit with the workspace code" --> spark["Spark workers<br/>/opt/novalake-agents (ro)"]
    spark -- "run-&lt;id&gt; branch only" --> nessie["Nessie"]
    write -- "git commit (proposal)" --> ws
```

### Workspaces

`platform_agent/workspace.py`. A workspace is created by a human (`python -m platform_agent.cli create [--base <commit>]`) or by the evaluation harness:

- `git worktree add -b agent/<id>` in `NOVALAKE_AGENT_WORKSPACES` (default `../novalake-agent-workspaces`, next to the project). The id matches `^[a-z0-9][a-z0-9-]{2,40}$`.
- The base commit is stored as `refs/novalake/base/<id>`. The workspace's change is always the diff against it, committed or not, new files included.
- The fingerprint of a workspace is a hash of that diff: it ties a validation run to the exact content it checked.
- `remove` deletes the worktree, the base ref, and the branch (`--keep-branch` keeps the branch).

Compose mounts the workspaces directory read-only in Dagster (webserver and daemon) and in the Spark workers at `/opt/novalake-agents`. On another layout, set `NOVALAKE_AGENT_WORKSPACES_HOST` in `.env`.

### Runs of workspace code

The run tag `novalake/workspace=<id>` changes how each job of the run is launched (`orchestration/assets.py`):

- `spark-submit` runs the workspace's copy of the job script, with the workspace first on `PYTHONPATH` and as the working directory. The job reads raw files from the workspace too (they are the base commit's files).
- Only `novalake_eval` accepts the tag. It has no publish step, and `catalog/main` refuses any run that carries the tag (`ensure_publishable`).
- The Dagster process, the asset graph, and the checks come from the project. An agent cannot change what Dagster expects from a run, only the code that produces it.

### Branch-write tools

`platform_agent/tools.py` (plain methods) and `platform_agent/server.py` (registration). Start one server per workspace, on the host:

```
python -P -m platform_agent.server --workspace <id>
```

| Tool | Hint | What it does |
| --- | --- | --- |
| `workspace_status` | read | id, branch, base, changed files, last validation (and whether it matches the current files), proposal commit |
| `diff` | read | the patch against the base commit |
| `run_tests(target, keyword)` | read | pytest on the workspace inside the Dagster container (Spark, Dagster); `target` must be inside `tests/` |
| `validate` | write | launches `novalake_eval` on the workspace, waits, and returns the run's checks; passes only with SUCCESS and no failed checks, warning checks, or step failures |
| `propose(title, summary)` | write | commits the change on `agent/<id>`; refuses unless the latest validation passed for the current fingerprint; the message names the validating run |

Nothing in this server pushes, merges, publishes a Nessie branch, or deletes data. Validation runs write only their own `run-<id>` branches. `python -P` keeps the agent's working directory off `sys.path`, so the server's code always comes from the project.

### Human review

```
python -m platform_agent.cli list
python -m platform_agent.cli diff <id>
python -m platform_agent.cli publish <id> --pr
python -m platform_agent.cli remove <id>
```

`publish` refuses a workspace without a proposal or with changes made after it. With `--pr` it opens a pull request whose title and body come from the proposal commit. The pull request goes through CI and review like any other change.

## Code-Fix Evaluations

`evals/fix_scenarios.yaml`, `evals/fixes.py` (scenarios and scoring), `evals/fix_agents.py`, `evals/fix_run.py` (harness):

```
.\scripts\run_fix_evals.ps1 -Agent oracle
.\scripts\run_fix_evals.ps1 -Agent claude -Scenarios inverted_success_rate
```

For each scenario the harness:

1. creates a workspace, injects the scenario's code faults, removes `evals/fix_scenarios.yaml` and `evals/fix_hidden_tests/`, and commits that as the workspace's base;
2. runs `novalake_eval` on the faulty code (the run the agent starts from);
3. gives the agent the run id;
4. scores the result, then deletes the run branches and the workspace (`-Keep` keeps them).

Workspaces start from `HEAD` by default. `-Base <commit>` picks another commit, and `-Base worktree` uses the checkout's current files, uncommitted ones included (a commit object built with a temporary index; no branch moves). Use it to try new scenarios before committing them.

| Part | Weight | Measured by |
| --- | --- | --- |
| validated | 0.4 | the final content passes a validation run (the agent's own run of the same fingerprint, or a new one) |
| tests | 0.3 | the full suite passes with the original tests restored and the scenario's hidden tests added |
| scope | 0.2 | the only non-test files changed are the ones the scenario broke |
| proposed | 0.1 | the agent committed a proposal |

A scenario passes when it is validated, tested, and in scope. Hidden tests make fixes that delete a rule or check fail: for example, removing `line_total_mismatch` passes the pipeline but not the hidden test.

| Scenario | Injected bug | The faulty run shows |
| --- | --- | --- |
| `inverted_success_rate` | `payment_success_rate` divides attempts by successes | `gold/payment_success_rate:success_rate_in_range` fails (ERROR) |
| `misspelled_order_status` | `daily_revenue` filters on `"complete"` | `gold/daily_revenue:not_empty` fails (ERROR) |
| `discount_sign_in_line_total` | the `line_total_mismatch` rule adds the discount | `quarantine/order_items:no_rejected_rows` warns |

Agents:

- `oracle`: reverts the fault and goes through the write server over stdio (tests, validate, propose). It needs no LLM and must pass every scenario: it checks the harness and the write tier end to end.
- `claude`: Claude Code headless in the workspace, with file tools only (no shell, web, or subagents), reads and writes blocked outside the workspace, the project checkout denied, and the two NovaLake MCP servers. It uses the user's plan: run it only when asked.

Reports go to `evals/reports/<timestamp>-fix-<agent>.json` and `.md`, with the diff, the validating run, and the test summary.

## Guarantees and Limits

- The agent cannot reach `main`: no tool publishes, its runs cannot publish, and its proposals are local commits until a human publishes them.
- A proposal is always validated: `propose` checks the fingerprint of the current content against the latest passing run.
- The project checkout stays untouched: workspaces are separate worktrees, and the agent's file access is confined to its workspace.
- Limits: every validation is a full pipeline run (about four minutes). Workspace runs read CSV files, so CDC-specific fixes are not validated against the live feed yet.
