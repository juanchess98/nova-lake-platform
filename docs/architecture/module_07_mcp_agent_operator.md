# Module 7 - Platform MCP Server and Read-Only Agent Operator

Module 7 gives agents typed, read-only access to the platform through the Model Context Protocol (MCP), and measures how well an agent diagnoses a failed run. Tables, namespaces, jobs, and the published data are unchanged. Rationale: ADR-018 in `docs/decisions.md`.

## What Changed

| Area | Module 6 | Module 7 |
| --- | --- | --- |
| Agent access | none: five separate APIs and UIs | NovaLake MCP server with eleven read-only tools (`http://localhost:8765/mcp`) |
| Permission model | n/a | tool tiers: `read` (this server), `branch-write` (Module 9), `publish` (humans only) |
| Job failures in Dagster | "external process failed with code 1" | the job's exception logged as an ERROR event of the step |
| Fault testing | unit tests of rules and checks | six injected-fault scenarios run through the real pipeline on a branch |
| Agent quality | unknown | scored per scenario (baseline and Claude Code) |
| Dagster jobs | `novalake_pipeline` | plus `novalake_eval`: the same steps without publishing |

## Components

```mermaid
flowchart LR
    agent["Agent<br/>(Claude Code, baseline, any MCP client)"] -- "MCP, read tier" --> server["NovaLake MCP server :8765<br/>platform_mcp"]
    server -- GraphQL --> dagster["Dagster<br/>runs, steps, checks, job errors"]
    server -- REST --> marquez["Marquez<br/>lineage"]
    server -- REST --> nessie["Nessie<br/>branches"]
    server -- "one SELECT, no files, no network" --> duck["DuckDB<br/>tables on any branch"]
    server -- read-only mount --> repo["contract, registry,<br/>raw source files"]
    harness["Evaluation harness<br/>evals/run.py"] -- "launch novalake_eval<br/>tag novalake/raw_dir" --> dagster
    harness -- "run id" --> agent
    harness -- "inject faults into a copy" --> work["evals/.work/&lt;token&gt;/raw"]
```

### Tools

| Tool | Answers | Source |
| --- | --- | --- |
| `list_datasets` | What datasets exist, with which tables, versions, owners? | contract + registry |
| `describe_dataset` | Columns, constraints and the rules they generate, keys, foreign keys, freshness, tables, checks, writing job | contract + registry |
| `list_runs` | Recent runs and their status | Dagster |
| `get_run_status` | Steps, step failures, job error logs, failed and warning checks, row and rejection counts, the run's branch | Dagster + Nessie |
| `get_asset_checks` | Check results of one table in a run | Dagster |
| `list_branches` | `main` and the `run-*` branches kept by failed or unpublished runs, with changed tables | Nessie |
| `get_lineage` | Upstream and downstream datasets and jobs | Marquez |
| `query` | One read-only SELECT on any branch | DuckDB |
| `run_quality_check` | Re-check a table against its contract on any branch (count, columns and types, key uniqueness, NULLs) | DuckDB + contract |
| `get_rejections` | Quarantined rows by rule, with the original records | DuckDB |
| `inspect_source_file` | The raw CSV a run read: exists, header vs contract, rows, samples | files (read-only) |
| `get_ingestion_status` | CDC feed health: connector, replication slot, offsets, lag, Silver watermarks (added in Module 8) | Kafka Connect + Postgres + Nessie |
| `get_change_policy` | Who decides a change to a path or a change type, and what it needs (added with ADR-021) | `governance/framework.yaml` |

Tool errors (unknown table, refused SQL, unreachable service) return `{"error": ...}` to the agent instead of failing the call, so it can correct itself.

### Read-only SQL

The `query` tool checks the statement with DuckDB's own parser and accepts exactly one SELECT-type statement (`SELECT`, `WITH`, `DESCRIBE`, `SHOW`, `SUMMARIZE`). The connection attaches the catalog READ_ONLY, disables the local and HTTP file systems, turns off extension autoloading, and locks the configuration. Iceberg tables on MinIO remain readable; `read_csv('/etc/...')`, `COPY`, `ATTACH`, `INSTALL`, and `SET` are refused. Results are capped at 500 rows and queries are interrupted after 60 s.

### Permission tiers

| Tier | Can | Where |
| --- | --- | --- |
| `read` | observe everything listed above | this server (Module 7); every tool carries `readOnlyHint` and `novalake/tier: read` |
| `branch-write` | write only in the agent's own Nessie branch and Git branch | Module 9, a separate tool set |
| `publish` | merge into `main`, merge pull requests | never an agent tool: humans decide |

## Fault-Injection Evaluations

```mermaid
flowchart LR
    scenario["scenario<br/>evals/scenarios.yaml"] --> copy["copy data/raw<br/>break the copy"]
    copy --> run["novalake_eval run<br/>on branch run-&lt;id&gt;"]
    run --> agent["agent diagnoses<br/>run id + MCP tools only"]
    agent --> score["score vs expected"]
    score --> cleanup["delete branch<br/>and work files"]
```

| Scenario | Fault | Expected outcome | Root cause | Evidence |
| --- | --- | --- | --- | --- |
| `missing_column_orders` | drop `orders.payment_method` | failed | `missing_columns` | `bronze/orders:has_contract_columns` |
| `unexpected_column_products` | add `products.discount_code` | succeeded with warnings | `unexpected_columns` | `bronze/products:no_unexpected_columns` |
| `missing_file_shipments` | delete `shipments.csv` | failed | `missing_source_file` | step error of `bronze_shipments` |
| `empty_file_customers` | keep only the header of `customers.csv` | failed | `empty_source_file` | `bronze/customers:not_empty` |
| `invalid_values_payments` | 20% of `payment_status` = `refunded` | succeeded with warnings | `invalid_values` | `quarantine/payments:no_rejected_rows` |
| `broken_references_order_items` | 10% of `product_id` = `PROD999999` | succeeded with warnings | `broken_references` | `quarantine/order_items:no_rejected_rows` |

How a scenario stays honest and safe:

- `data/raw` is never modified. The copy lives in `evals/.work/<random token>/raw` (git-ignored); the token does not reveal the scenario.
- The run tag `novalake/raw_dir` becomes `NOVALAKE_RAW_DIR` for the jobs (`core.config.raw_file_path`); paths outside the project are rejected.
- `novalake_eval` has no publish step, so even a run that only raised warnings never reaches `main`. The harness deletes the run's branch after scoring (`--keep` keeps it).
- The agent gets only the run id and the MCP server. The Claude Code adapter runs in an empty directory with no built-in tools (`--tools ""`), only the novalake server (`--strict-mcp-config`), and a JSON schema for the answer.

Scoring: root cause 0.4, dataset 0.3, named checks 0.2 (share of the expected checks the diagnosis names), run outcome 0.1. A scenario passes at 0.7.

## Operations

- MCP endpoint: `http://localhost:8765/mcp` (Streamable HTTP, host loopback only), used by clients inside Docker (`http://mcp:8765/mcp`, the baseline).
- Host clients use stdio through the container: `docker exec -i novalake-mcp python -m platform_mcp.server`. `.mcp.json` registers that command for Claude Code, and `run_evals -Agent claude` passes it to the harness (`--mcp-command`). Reason: Avast on the development host rewrote local HTTP responses that looked like MCP (a `transfer-encoding: chunked` header over an unchunked body), first for any path ending in `mcp` and then for the `tools/list` body on another path. The CLI connected but saw no tools. A `docker exec` pipe has no HTTP to rewrite.
- Before launching any scenario, the harness runs `initialize` and `tools/list` over the agent's transport (`evals.agents.check_mcp_server`) and stops with an explanation if the server does not list its tools.
- Evaluations: `.\scripts\run_evals.ps1 -Agent baseline` (in the Dagster container) or `-Agent claude [-Model <model>] [-ClaudeBin <path>]` (on the host, needs a logged-in Claude Code CLI and Docker). Reports: `evals/reports/<timestamp>-<agent>.md` and `.json`.
- Each scenario runs the pipeline, about three minutes on the local cluster.

## Verification (2026-11-30)

- Tests: 165 passed in the Dagster container (`run_job test`), including the tools against fake services, the read-only SQL guards on a real DuckDB, the MCP server's tool list and annotations, fault injection, scoring, and the baseline rules. `ruff check` clean.
- MCP over HTTP: the `mcp` service answered an MCP client from another container (`http://mcp:8765/mcp`): 11 tools, all `readOnlyHint`. `COPY ... TO` through `query` was refused; `read_csv` of a container file and HTTP reads are blocked by the disabled file systems.
- Baseline agent, final run (report `20261130T201846Z-baseline`): 6/6 scenarios passed, mean score 1.00.

  | Scenario | Run | Pipeline time | Diagnosis |
  | --- | --- | --- | --- |
  | missing_column_orders | FAILURE | 60 s | missing_columns, orders |
  | unexpected_column_products | SUCCESS (warnings) | 166 s | unexpected_columns, products |
  | missing_file_shipments | FAILURE | 136 s | missing_source_file, shipments |
  | empty_file_customers | FAILURE | 56 s | empty_source_file, customers |
  | invalid_values_payments | SUCCESS (warnings) | 146 s | invalid_values, payments |
  | broken_references_order_items | SUCCESS (warnings) | 146 s | broken_references, order_items |

- After every scenario the harness deleted the run's branch and work files: only `main` remained in Nessie.
- The first runs found two platform gaps (ADR-018), both fixed and covered by tests:
  - `missing_file_shipments` scored 0.60: Dagster only showed "external process failed with code 1". Jobs now log their exception through Pipes, and `get_run_status` returns it in `error_logs`.
  - `unexpected_column_products` failed the run: the extra column reached Silver and failed `matches_contract_schema`. Silver now keeps only the contract columns.
  - A third issue was in the baseline itself: in `broken_references_order_items` the cascade reason `order_subtotal_mismatch` outnumbered `unknown_product`. Any `unknown_*` reason now means broken references.
- Regular pipeline after the changes: run `3fa9b0b1` succeeded with 68/68 checks and published 24 tables; Gold is unchanged (1155 days, 22,234,502.95).
- Claude Code agent: the adapter runs the CLI bundled with the desktop app, which needs its own login outside the app (`claude auth login`).
  - Over HTTP from the host it scored 0.10 twice without diagnosing anything: Avast rewrote the server's responses, first on the `/mcp` path and then the `tools/list` body, and Claude reported that it had no tools. Host clients now use stdio through `docker exec`.
  - Over stdio (2026-12-01, default model, reports `20261201T165234Z-claude` and `20261201T175551Z-claude`): 6/6 scenarios passed, mean score 1.00, the same as the baseline. Costs are the CLI's API-equivalent estimate; the runs used a Claude Pro subscription.

    | Scenario | Turns | Agent time | Est. cost | What it found |
    | --- | --- | --- | --- | --- |
    | missing_column_orders | 4 | 14 s | US$0.10 | `payment_method` missing from the CSV (`has_contract_columns`), downstream steps skipped |
    | unexpected_column_products | 4 | 12 s | US$0.08 | extra `discount_code` column (WARN), silver and gold built normally |
    | missing_file_shipments | 4 | 13 s | US$0.07 | `FileNotFoundError` for `shipments.csv` in the step's error log |
    | empty_file_customers | 4 | 15 s | US$0.07 | header only, 0 rows, blocking `not_empty` |
    | invalid_values_payments | 6 | 15 s | US$0.10 | 3,424 of 16,800 payments with `refunded`, outside the allowed values |
    | broken_references_order_items | 7 | 24 s | US$0.12 | 3,519 rows with `PROD999999` (`unknown_product`), and the 5,395 cascade `order_subtotal_mismatch` rows explained as a consequence |

  - Unlike the baseline, Claude explains the impact (skipped steps, quarantine size, cascades) and recommends an action for each run.
- After these changes, 174 tests pass in the Dagster container, including the real server over HTTP and over stdio answering the harness preflight.

## Known Limits

- Six single-cause scenarios: they cover the failure types the contract checks today, not incidents with several causes or flaky infrastructure.
- The baseline is written against these failure types, so it is a floor and a self-test of the tools, not a general agent.
- The tools depend on the Dagster GraphQL schema and the Marquez API, which can change on upgrades.
- The server has no authentication: it is bound to the host loopback for local use only.
