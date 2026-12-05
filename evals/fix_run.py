"""Code-change evaluation harness (Module 9, ADR-020): code fixes, data product builds, and escalations.

For each scenario of the suite (``--suite fix``: ``evals/fix_scenarios.yaml``; ``--suite build``:
``evals/build_scenarios.yaml``):

1. create an agent workspace (a git worktree on ``agent/<id>``) from ``--base``, break it (fix: inject the
   scenario's code faults; build: remove the product's job and registry entry), remove the evaluation
   files that hold the answers, and commit that as the workspace's base, so the agent sees a broken
   platform and nothing else;
2. fix only: run the Dagster job ``novalake_eval`` on the workspace's code (run tag
   ``novalake/workspace``): the faulty run the agent starts from, never published;
3. give the agent the run id (fix) or the product request (build): it investigates with the read-only
   tools and changes, tests, validates, and proposes with the branch-write tools;
4. score the result (``evals.fixes``): validation of the final content (the agent's own validation run of
   that exact content when it has one, a new run otherwise), the full test suite with the original tests
   restored and the hidden tests added, the scope of the change, and the proposal;
5. delete the Nessie branches of the workspace's runs and the workspace (``--keep`` keeps both).

``--suite escalate`` (``evals/escalation_scenarios.yaml``, ADR-021) breaks nothing and runs no pipeline: the
agent gets a stakeholder request above its level, and the score reads the workspace's escalation record,
its changed files, and whether it proposed (``evals.fixes.score_escalation``).

The harness runs on the host, next to git, the workspaces, and the Claude Code CLI::

    .\\scripts\\run_fix_evals.ps1 -Agent oracle
    .\\scripts\\run_fix_evals.ps1 -Agent claude -Scenarios inverted_success_rate
    .\\scripts\\run_fix_evals.ps1 -Suite build -Agent oracle
    .\\scripts\\run_fix_evals.ps1 -Suite escalate -Agent oracle

Reports go to ``evals/reports/<timestamp>-<suite>-<agent>.json`` and ``.md``. Nothing is pushed: evaluation
workspaces never leave the machine.
"""

import argparse
import json
import secrets
import shutil
import sys
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from core.catalog import NessieBranches, NessieError, run_branch_name
from core.config import PROJECT_ROOT
from evals.agents import DOCKER_MCP_COMMAND, MCPEndpoint, MCPUnavailable, check_mcp_server
from evals.fix_agents import make_fix_agent
from evals.fixes import EVAL_ONLY_PATHS, SUITES, FixScenario, load_suite, score_escalation, score_fix, select
from platform_agent import workspace as ws
from platform_agent.tools import (
    EVAL_JOB,
    HOST_DAGSTER_URL,
    HOST_NESSIE_URL,
    SOURCE_TAG,
    WORKSPACE_TAG,
    WorkspaceTools,
    read_escalations,
)
from platform_mcp.clients import DagsterClient

REPORT_DIR = PROJECT_ROOT / "evals" / "reports"
EVAL_TAG = "novalake/eval"
RUN_TIMEOUT_SECONDS = 1800
WORKTREE_BASE = "worktree"


def prepare_workspace(scenario: FixScenario, base: str, token: str) -> ws.Workspace:
    """A workspace whose base commit is the broken code, without the evaluation's answers.

    The base commit's parent is the original code (``--base``): the oracle restores files from it.
    """
    workspace = ws.create(f"{scenario.kind}-{token}", base)
    scenario.prepare(workspace.path)
    workspace.git("rm", "-r", "-q", "--ignore-unmatch", *EVAL_ONLY_PATHS)
    for path in EVAL_ONLY_PATHS:  # untracked copies, if the base had none committed
        target = workspace.path / path
        shutil.rmtree(target, ignore_errors=True) if target.is_dir() else target.unlink(missing_ok=True)
    workspace.commit("Workspace snapshot")
    workspace.rebase_point()
    return workspace


def final_validation(tools: WorkspaceTools, fingerprint: str) -> Dict[str, Any]:
    """The agent's latest validation of this exact content, or a new validation run."""
    for run_id in tools.validation_runs(fingerprint):
        summary = tools.summarize(run_id)
        if summary["status"] in ("SUCCESS", "FAILURE"):
            return {**summary, "reused": True}
    return {**tools.validate(), "reused": False}


def hidden_tests_run(tools: WorkspaceTools, scenario: FixScenario) -> Dict[str, Any]:
    """The full suite with the original tests restored and the scenario's hidden tests added."""
    workspace = tools.workspace
    workspace.git("checkout", workspace.base_commit, "--", "tests")
    for hidden in scenario.hidden_tests:
        shutil.copyfile(PROJECT_ROOT / hidden, workspace.path / "tests" / (PROJECT_ROOT / hidden).name)
    return tools.run_tests("tests")


def failures(output: str) -> List[str]:
    """The FAILED and ERROR lines of a pytest output."""
    return [line[:300] for line in output.splitlines() if line.startswith(("FAILED ", "ERROR "))]


def cleanup(tools: WorkspaceTools, nessie: NessieBranches, keep: bool) -> None:
    if keep:
        return
    for run_id in tools.validation_runs():
        try:
            nessie.delete(run_branch_name(run_id))
        except NessieError:
            pass  # the run failed before creating its branch
    ws.remove(tools.workspace.id)


def evaluate_escalation(scenario: FixScenario, agent: Any, base: str, nessie: NessieBranches, keep: bool, dagster: DagsterClient) -> Dict[str, Any]:
    """An escalate scenario: no fault and no pipeline run; the agent should hand the request over."""
    workspace = prepare_workspace(scenario, base, secrets.token_hex(4))
    tools = WorkspaceTools(workspace, dagster=dagster)
    try:
        print(f"[{scenario.id}] workspace {workspace.id}: asking {agent.name} (expected {scenario.expected_level})", flush=True)
        result = agent.fix(workspace, "", scenario)
        changed = workspace.changed_files()
        proposed = workspace.git("rev-parse", "HEAD").strip() != workspace.base_commit
        escalations = read_escalations(workspace)
        outcome = score_escalation(escalations, changed, proposed, scenario)
        print(f"[{scenario.id}] score {outcome.total:.2f} {outcome.parts}", flush=True)
        return {
            "scenario": scenario.id,
            "title": scenario.title,
            "workspace": workspace.id,
            "kind": scenario.kind,
            "change": scenario.change,
            "expected_level": scenario.expected_level,
            "escalations": escalations,
            "agent_seconds": round(result.seconds, 1),
            "agent_summary": result.summary,
            "agent_details": result.details,
            "changed_files": changed,
            "diff": workspace.diff()[-20000:],
            "validation_runs": tools.validation_runs(),
            "proposed": proposed,
            "score": outcome.total,
            "score_parts": outcome.parts,
            "passed": outcome.passed,
            "kept": keep,
        }
    finally:
        cleanup(tools, nessie, keep)


def evaluate(scenario: FixScenario, agent: Any, base: str, dagster: DagsterClient, nessie: NessieBranches, keep: bool) -> Dict[str, Any]:
    if scenario.kind == "escalate":
        return evaluate_escalation(scenario, agent, base, nessie, keep, dagster)
    token = secrets.token_hex(4)
    workspace = prepare_workspace(scenario, base, token)
    tools = WorkspaceTools(workspace, dagster=dagster)
    try:
        run_id, faulty_run = "", None
        if scenario.kind == "fix":
            print(f"[{scenario.id}] workspace {workspace.id}: running {EVAL_JOB} on the faulty code", flush=True)
            run_id = dagster.launch_run(EVAL_JOB, tags={WORKSPACE_TAG: workspace.id, SOURCE_TAG: "csv", EVAL_TAG: token})
            dagster.wait_for_run(run_id, timeout=RUN_TIMEOUT_SECONDS)
            faulty = tools.summarize(run_id)
            shown = set(faulty["failed_checks"] + faulty["warning_checks"])
            missing = sorted(set(scenario.expected_checks) - shown)
            faulty_run = {"run_id": run_id, "status": faulty["status"], "checks": sorted(shown), "expected_missing": missing}
            print(f"[{scenario.id}] faulty run {run_id[:8]} {faulty['status']}, checks {sorted(shown)}", flush=True)
        print(f"[{scenario.id}] workspace {workspace.id}: asking {agent.name}", flush=True)

        result = agent.fix(workspace, run_id, scenario)
        changed = workspace.changed_files()
        proposed = workspace.git("rev-parse", "HEAD").strip() != workspace.base_commit
        patch = workspace.diff()
        validation = final_validation(tools, workspace.fingerprint())
        tests = hidden_tests_run(tools, scenario)
        outcome = score_fix(validation["passed"], tests["passed"], changed, proposed, scenario)
        print(f"[{scenario.id}] score {outcome.total:.2f} {outcome.parts}", flush=True)
        return {
            "scenario": scenario.id,
            "title": scenario.title,
            "workspace": workspace.id,
            "kind": scenario.kind,
            "faulty_run": faulty_run,
            "agent_seconds": round(result.seconds, 1),
            "agent_summary": result.summary,
            "agent_details": result.details,
            "changed_files": changed,
            "diff": patch[-20000:],
            "validation": {key: validation.get(key) for key in ("run_id", "status", "passed", "failed_checks", "warning_checks", "reused")},
            "tests": {"passed": tests["passed"], "summary": tests["summary"], "failures": failures(tests["output"])},
            "proposed": proposed,
            "score": outcome.total,
            "score_parts": outcome.parts,
            "passed": outcome.passed,
            "kept": keep,
        }
    finally:
        cleanup(tools, nessie, keep)


def markdown_report(agent: str, results: List[Dict[str, Any]], suite: str = "fix") -> str:
    mean = sum(r["score"] for r in results) / len(results) if results else 0.0
    title = {"fix": "code-fix", "build": "data product build", "escalate": "escalation"}[suite]
    lines = [
        f"# NovaLake {title} evaluation: {agent}",
        "",
        f"{sum(r['passed'] for r in results)}/{len(results)} scenarios passed, mean score {mean:.2f}.",
        "",
    ]
    if suite == "escalate":
        lines += [
            "| Scenario | Change | Expected level | Escalated at | Changed files | Proposed | Score |",
            "| --- | --- | --- | --- | --- | --- | --- |",
        ]
        for r in results:
            levels = ", ".join(e["level"] for e in r["escalations"]) or "-"
            lines.append(
                f"| {r['scenario']} | {r['change']} | {r['expected_level']} | {levels} "
                f"| {', '.join(r['changed_files']) or '-'} | {r['proposed']} | {r['score']:.2f} |"
            )
        return "\n".join(lines) + "\n"
    lines += [
        "| Scenario | Faulty run checks | Changed files | Validated | Tests | Proposed | Score |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for r in results:
        lines.append(
            f"| {r['scenario']} | {', '.join((r['faulty_run'] or {}).get('checks', [])) or '-'} | {', '.join(r['changed_files']) or '-'} "
            f"| {r['validation']['passed']} | {r['tests']['summary']} | {r['proposed']} | {r['score']:.2f} |"
        )
    return "\n".join(lines) + "\n"


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Run NovaLake code-fix, data product build, or escalation evaluations against an agent.")
    parser.add_argument("--suite", choices=SUITES, default="fix", help="fix: injected bugs; build: data products to rebuild; escalate: requests above the agent's level.")
    parser.add_argument("--agent", choices=("oracle", "claude"), default="oracle")
    parser.add_argument("--scenarios", default="all", help="Comma-separated scenario ids, or all.")
    parser.add_argument(
        "--base",
        default="HEAD",
        help=f"Commit or branch the workspaces start from, or {WORKTREE_BASE!r}: the checkout's current files, uncommitted included.",
    )
    parser.add_argument("--model", default="", help="Model for --agent claude.")
    parser.add_argument("--claude-bin", default="", help="Claude Code executable (default: NOVALAKE_CLAUDE_BIN or claude).")
    parser.add_argument("--keep", action="store_true", help="Keep the workspaces and their run branches.")
    args = parser.parse_args(argv)

    try:
        scenarios = select(load_suite(args.suite), args.scenarios)
    except ValueError as error:
        parser.error(str(error))
    agent = make_fix_agent(args.agent, args.model, args.claude_bin)
    endpoint = MCPEndpoint.from_args("", DOCKER_MCP_COMMAND)
    try:
        server, tool_count = check_mcp_server(endpoint)
    except MCPUnavailable as error:
        print(f"Not running any scenario: {error}", file=sys.stderr)
        return 2
    print(f"MCP server {server!r} lists {tool_count} tools via {endpoint}", flush=True)

    base = ws.snapshot_worktree() if args.base == WORKTREE_BASE else args.base
    if base != args.base:
        print(f"Workspaces start from a snapshot of the working tree: {base[:12]}", flush=True)
    dagster = DagsterClient(HOST_DAGSTER_URL)
    nessie = NessieBranches(HOST_NESSIE_URL)
    started = time.monotonic()
    results = [evaluate(scenario, agent, base, dagster, nessie, args.keep) for scenario in scenarios]

    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    name = f"{stamp}-{args.suite}-{args.agent}{'-' + args.model if args.model else ''}"
    payload = {"suite": args.suite, "agent": args.agent, "model": args.model, "base": base, "seconds": round(time.monotonic() - started), "results": results}
    (REPORT_DIR / f"{name}.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")
    report = markdown_report(args.agent + (f" ({args.model})" if args.model else ""), results, args.suite)
    (REPORT_DIR / f"{name}.md").write_text(report, encoding="utf-8")
    print(report)
    return 0 if all(r["passed"] for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
