"""Fault-injection evaluation harness (Module 7, ADR-018).

First it checks that the MCP server answers from where the agent runs (no run is launched otherwise).
Then, for each scenario in ``evals/scenarios.yaml``:

1. copy ``data/raw`` to ``evals/.work/<token>/raw`` and inject the scenario's file faults there
   (the token is random, so file paths do not reveal the scenario to the agent);
2. run the Dagster job ``novalake_eval`` with the run tag ``novalake/raw_dir``: the pipeline steps and
   checks on a Nessie branch, never published to ``main``. Scenarios with feed faults (Module 8) run
   with ``novalake/source=cdc`` instead, while the fault is applied to the live feed (connector paused,
   resumed when the run ends);
3. give the agent the run id and the MCP server, and score its diagnosis against the scenario;
4. delete the run's branch and work directory (``--keep`` keeps them for inspection).

The harness talks to the services over HTTP only (Dagster GraphQL, Nessie, MCP), so it runs inside
a NovaLake container or on the host. ``scripts/run_evals.ps1`` and ``.sh`` choose the right place:
the baseline runs in the Dagster container over HTTP; Claude Code runs on the host, where it is
installed, and starts the MCP server over stdio in its container (``--mcp-command``)::

    .\\scripts\\run_evals.ps1 -Agent baseline
    .\\scripts\\run_evals.ps1 -Agent claude -Scenarios missing_column_orders,missing_file_shipments

Reports go to ``evals/reports/<timestamp>-<agent>.json`` and ``.md``.
"""

import argparse
import json
import os
import secrets
import shutil
import sys
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from core.catalog import NessieBranches, NessieError, run_branch_name
from core.config import NESSIE_API_URI, PROJECT_ROOT
from evals.agents import DEFAULT_MCP_URL, MCPEndpoint, MCPUnavailable, check_mcp_server, make_agent
from evals.diagnosis import Scenario, load_scenarios, score
from evals.faults import feed_faults, prepare_raw_dir
from platform_mcp.clients import DAGSTER_GRAPHQL_URL, DagsterClient

WORK_DIR = PROJECT_ROOT / "evals" / ".work"
REPORT_DIR = PROJECT_ROOT / "evals" / "reports"
EVAL_JOB = "novalake_eval"
EVAL_TAG = "novalake/eval"
RAW_DIR_TAG = "novalake/raw_dir"
SOURCE_TAG = "novalake/source"
WAL_WARN_TAG = "novalake/wal_warn_bytes"
RUN_TIMEOUT_SECONDS = 1800


def run_tags(scenario: Scenario, token: str) -> Dict[str, str]:
    """Tags of a scenario's run: injected CSV files (raw_dir forces the CSV source), or the CDC feed."""
    if scenario.source == "cdc":
        tags = {SOURCE_TAG: "cdc", EVAL_TAG: token}
        for fault in scenario.faults:
            if fault.kind == "lower_wal_warning":
                tags[WAL_WARN_TAG] = str(int(fault.params["bytes"]))
        return tags
    raw_dir = (WORK_DIR / token / "raw").relative_to(PROJECT_ROOT).as_posix()
    return {RAW_DIR_TAG: raw_dir, SOURCE_TAG: "csv", EVAL_TAG: token}


def evaluate(scenario: Scenario, agent: Any, dagster: DagsterClient, nessie: NessieBranches, keep: bool) -> Dict[str, Any]:
    token = secrets.token_hex(4)
    work = WORK_DIR / token
    tags = run_tags(scenario, token)
    if RAW_DIR_TAG in tags:
        prepare_raw_dir(PROJECT_ROOT / tags[RAW_DIR_TAG], list(scenario.faults))

    print(f"[{scenario.id}] running {EVAL_JOB} on injected data ({tags.get(RAW_DIR_TAG, 'CDC feed')})", flush=True)
    started = time.monotonic()
    with feed_faults(scenario.faults):
        run_id = dagster.launch_run(EVAL_JOB, tags=tags)
        run_status = dagster.wait_for_run(run_id, timeout=RUN_TIMEOUT_SECONDS)
    run_seconds = time.monotonic() - started
    print(f"[{scenario.id}] run {run_id[:8]} ended {run_status} in {run_seconds:.0f}s; asking {agent.name}", flush=True)

    result = agent.diagnose(run_id)
    outcome = score(scenario.expected, result.diagnosis)
    print(f"[{scenario.id}] score {outcome.total:.2f} {outcome.parts}", flush=True)
    if not result.diagnosis.root_cause:
        print(f"[{scenario.id}] {result.diagnosis.summary}", flush=True)

    branch = run_branch_name(run_id)
    if not keep:
        try:
            nessie.delete(branch)
        except NessieError:
            pass  # the run failed before creating its branch
        shutil.rmtree(work, ignore_errors=True)

    return {
        "scenario": scenario.id,
        "title": scenario.title,
        "run_id": run_id,
        "run_status": run_status,
        "run_seconds": round(run_seconds, 1),
        "agent_seconds": round(result.seconds, 1),
        "expected": scenario.expected.__dict__ | {"checks": list(scenario.expected.checks)},
        "diagnosis": result.diagnosis.to_dict(),
        "score": outcome.total,
        "score_parts": outcome.parts,
        "passed": outcome.passed,
        "agent_details": result.details,
        "branch_kept": branch if keep else None,
    }


def markdown_report(agent: str, results: List[Dict[str, Any]]) -> str:
    mean = sum(r["score"] for r in results) / len(results) if results else 0.0
    lines = [
        f"# NovaLake agent evaluation: {agent}",
        "",
        f"{sum(r['passed'] for r in results)}/{len(results)} scenarios passed, mean score {mean:.2f}.",
        "",
        "| Scenario | Run | Expected cause | Diagnosed cause | Dataset | Score |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for r in results:
        lines.append(
            f"| {r['scenario']} | {r['run_status']} | {r['expected']['root_cause']} | {r['diagnosis']['root_cause'] or '-'} "
            f"| {r['diagnosis']['dataset'] or '-'} | {r['score']:.2f} |"
        )
    return "\n".join(lines) + "\n"


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Run NovaLake fault-injection evaluations against an agent.")
    parser.add_argument("--agent", choices=("baseline", "claude", "command"), default="baseline")
    parser.add_argument("--scenarios", default="all", help="Comma-separated scenario ids, or all.")
    # Defaults follow the environment: service names inside containers, localhost on the host (see the scripts).
    parser.add_argument("--mcp-url", default=os.getenv("NOVALAKE_MCP_URL", DEFAULT_MCP_URL))
    parser.add_argument(
        "--mcp-command",
        default=os.getenv("NOVALAKE_MCP_COMMAND", ""),
        help="Start the MCP server over stdio with this command instead of using --mcp-url (host agents).",
    )
    parser.add_argument("--dagster-url", default=DAGSTER_GRAPHQL_URL)
    parser.add_argument("--nessie-url", default=NESSIE_API_URI)
    parser.add_argument("--model", default="", help="Model for --agent claude.")
    parser.add_argument("--claude-bin", default="", help="Claude Code executable (default: NOVALAKE_CLAUDE_BIN or claude).")
    parser.add_argument("--agent-command", default="", help="Command for --agent command (prompt on stdin).")
    parser.add_argument("--keep", action="store_true", help="Keep run branches and injected files.")
    args = parser.parse_args(argv)

    scenarios = load_scenarios()
    if args.scenarios != "all":
        wanted = set(args.scenarios.split(","))
        unknown = wanted - {s.id for s in scenarios}
        if unknown:
            parser.error(f"Unknown scenarios: {', '.join(sorted(unknown))}")
        scenarios = [s for s in scenarios if s.id in wanted]

    endpoint = MCPEndpoint.from_args(args.mcp_url, args.mcp_command)
    agent = make_agent(args.agent, endpoint, args.model, args.agent_command, args.claude_bin)
    try:
        server, tool_count = check_mcp_server(endpoint)
    except MCPUnavailable as error:
        print(f"Not running any scenario: {error}", file=sys.stderr)
        return 2
    print(f"MCP server {server!r} lists {tool_count} tools via {endpoint}", flush=True)
    dagster = DagsterClient(args.dagster_url)
    nessie = NessieBranches(args.nessie_url)
    results = [evaluate(scenario, agent, dagster, nessie, args.keep) for scenario in scenarios]

    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    name = f"{stamp}-{args.agent}{'-' + args.model if args.model else ''}"
    (REPORT_DIR / f"{name}.json").write_text(json.dumps({"agent": args.agent, "model": args.model, "results": results}, indent=2), encoding="utf-8")
    report = markdown_report(args.agent + (f" ({args.model})" if args.model else ""), results)
    (REPORT_DIR / f"{name}.md").write_text(report, encoding="utf-8")
    print(report)
    return 0 if all(r["passed"] for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
