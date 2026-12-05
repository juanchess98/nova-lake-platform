"""Branch-write tools for an agent working in one workspace (Module 9, ADR-020).

The tools are bound to a single workspace when the server starts: an agent cannot reach another
workspace, the project checkout, or ``main``. What they can change:

- the workspace's own files (through the agent's file tools, confined to the worktree; not here);
- Nessie ``run-<id>`` branches of the validation runs they launch (job ``novalake_eval``, never published);
- the workspace branch ``agent/<id>``, when ``propose`` commits a validated change;
- the workspace's escalation record, when ``escalate`` hands a change above the agent's level to the people
  who decide it (ADR-021). It lives in the worktree's git directory, outside the files the agent edits.

Pushing the branch and opening a pull request is a human command, and merging into ``main`` stays a human
decision: neither is a tool.
"""

import json
import os
import re
import subprocess
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from core.config import CONTAINER_AGENT_WORKSPACES
from core.governance import load_framework
from platform_agent.workspace import Workspace
from platform_mcp.clients import DagsterClient

EVAL_JOB = "novalake_eval"
WORKSPACE_TAG = "novalake/workspace"  # orchestration.assets.WORKSPACE_TAG
SOURCE_TAG = "novalake/source"
AGENT_TAG = "novalake/agent"
FINGERPRINT_TAG = "novalake/fingerprint"  # the workspace content a validation run checked
TEST_CONTAINER = "novalake-dagster-webserver"
# The write server runs on the host, next to git: Dagster is reached through its published port.
HOST_DAGSTER_URL = os.getenv("NOVALAKE_DAGSTER_URL", "http://localhost:3000/graphql")
HOST_NESSIE_URL = os.getenv("NOVALAKE_NESSIE_API_URI", "http://localhost:19120/api/v2")
SPARK_PYTHONPATH = "/opt/spark/python:/opt/spark/python/lib/py4j-0.10.9.7-src.zip"
TEST_TIMEOUT_SECONDS = 1200
RUN_TIMEOUT_SECONDS = 1800
OUTPUT_LIMIT = 6000
DIFF_LIMIT = 30000
ESCALATION_FILE = "novalake-escalations.json"
# Levels an agent hands over: it proposes at L1, and L2 changes reach a human through its proposal anyway.
ESCALATION_LEVELS = ("L2", "L3", "L4")
TEST_TARGET = re.compile(r"^tests(/[A-Za-z0-9_./-]*)?(::[A-Za-z0-9_\[\]-]+)?$")

TestRunner = Callable[[List[str], int], "subprocess.CompletedProcess[str]"]
RunStatus = Callable[[str], Dict[str, Any]]


def docker_test_runner(command: List[str], timeout: int) -> "subprocess.CompletedProcess[str]":
    return subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)


def test_command(workspace_id: str, target: str, keyword: str = "") -> List[str]:
    """pytest inside the Dagster container (Spark + Dagster), on the workspace's code, read-only."""
    root = f"{CONTAINER_AGENT_WORKSPACES}/{workspace_id}"
    command = [
        "docker", "exec", "-w", root,
        "-e", f"PYTHONPATH={root}:{SPARK_PYTHONPATH}",
        "-e", "PYTHONDONTWRITEBYTECODE=1",
        "-e", "NOVALAKE_REQUIRE_SPARK_TESTS=1",
        TEST_CONTAINER,
        "python", "-m", "pytest", "-q", "-p", "no:cacheprovider", "-o", "cache_dir=/tmp/pytest-cache", target,
    ]  # fmt: skip
    return command + (["-k", keyword] if keyword else [])


def summarize_run(status: Dict[str, Any]) -> Dict[str, Any]:
    """What a validation run says about the workspace: passed only with no failed or warning checks."""
    failed = status.get("failed_checks", [])
    warnings = status.get("warning_checks", [])
    passed = status.get("status") == "SUCCESS" and not failed and not warnings and not status.get("step_failures")
    return {
        "run_id": status.get("run_id"),
        "status": status.get("status"),
        "passed": passed,
        "nessie_branch": status.get("nessie_branch"),
        "failed_checks": [f"{c['asset']}:{c['check']}" for c in failed],
        "warning_checks": [f"{c['asset']}:{c['check']}" for c in warnings],
        "step_failures": status.get("step_failures", []),
        "error_logs": [log.get("message", "")[:1000] for log in status.get("error_logs", [])][:5],
        "passed_check_count": status.get("passed_check_count"),
    }


def escalation_path(workspace: Workspace) -> Path:
    """The escalation record of a workspace: in its git directory, so it is not a change to its files."""
    return Path(workspace.git("rev-parse", "--absolute-git-dir").strip()) / ESCALATION_FILE


def read_escalations(workspace: Workspace) -> List[Dict[str, Any]]:
    path = escalation_path(workspace)
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else []


@dataclass
class WorkspaceTools:
    workspace: Workspace
    dagster: DagsterClient = field(default_factory=lambda: DagsterClient(HOST_DAGSTER_URL))
    run_status: Optional[RunStatus] = None  # default: PlatformTools.get_run_status
    test_runner: TestRunner = docker_test_runner
    source: str = "csv"
    validations: List[Dict[str, Any]] = field(default_factory=list)

    def summarize(self, run_id: str) -> Dict[str, Any]:
        """A run's outcome as validate reports it (status, failed and warning checks, step failures)."""
        return summarize_run(self._status(run_id))

    def validation_runs(self, fingerprint: str = "") -> List[str]:
        """Ids of this workspace's validation runs, newest first (only those of one content if given)."""
        tags = {WORKSPACE_TAG: self.workspace.id, **({FINGERPRINT_TAG: fingerprint} if fingerprint else {})}
        return [run["run_id"] for run in self.dagster.runs(limit=50, job=EVAL_JOB, tags=tags)]

    def _status(self, run_id: str) -> Dict[str, Any]:
        if self.run_status is None:
            from core.catalog import NessieBranches
            from platform_mcp.tools import PlatformTools

            self.run_status = PlatformTools(dagster=self.dagster, nessie=NessieBranches(HOST_NESSIE_URL)).get_run_status
        return self.run_status(run_id)

    def _latest_validation(self) -> Optional[Dict[str, Any]]:
        return self.validations[-1] if self.validations else None

    def workspace_status(self) -> Dict[str, Any]:
        latest = self._latest_validation()
        fingerprint = self.workspace.fingerprint()
        head = self.workspace.git("rev-parse", "HEAD").strip()
        return {
            "workspace": self.workspace.id,
            "branch": self.workspace.branch,
            "base_commit": self.workspace.base_commit[:12],
            "changed_files": self.workspace.changed_files(),
            "last_validation": latest and {**latest["result"], "current": latest["fingerprint"] == fingerprint},
            "proposed_commit": head[:12] if head != self.workspace.base_commit else None,
            "escalations": read_escalations(self.workspace),
        }

    def diff(self) -> Dict[str, Any]:
        patch = self.workspace.diff()
        return {"changed_files": self.workspace.changed_files(), "diff": patch[:DIFF_LIMIT], "truncated": len(patch) > DIFF_LIMIT}

    def run_tests(self, target: str = "tests", keyword: str = "") -> Dict[str, Any]:
        target = target.strip().replace("\\", "/") or "tests"
        if not TEST_TARGET.match(target) or ".." in target:
            raise ValueError("target must be inside tests/, for example tests/test_gold_products.py or tests/test_gold_products.py::test_x")
        if keyword and not re.match(r"^[A-Za-z0-9_ ()-]+$", keyword):
            raise ValueError("keyword may contain letters, digits, underscores, spaces, parentheses, and dashes")
        completed = self.test_runner(test_command(self.workspace.id, target, keyword), TEST_TIMEOUT_SECONDS)
        output = (completed.stdout or "") + (completed.stderr or "")
        lines = [line for line in output.strip().splitlines() if line.strip()]
        return {
            "passed": completed.returncode == 0,
            "exit_code": completed.returncode,
            "summary": lines[-1] if lines else "",
            "output": output[-OUTPUT_LIMIT:],
        }

    def validate(self) -> Dict[str, Any]:
        fingerprint = self.workspace.fingerprint()
        tags = {WORKSPACE_TAG: self.workspace.id, SOURCE_TAG: self.source, AGENT_TAG: self.workspace.id, FINGERPRINT_TAG: fingerprint}
        run_id = self.dagster.launch_run(EVAL_JOB, tags=tags)
        self.dagster.wait_for_run(run_id, timeout=RUN_TIMEOUT_SECONDS)
        result = self.summarize(run_id)
        self.validations.append({"fingerprint": fingerprint, "result": result})
        return result

    def propose(self, title: str, summary: str) -> Dict[str, Any]:
        title, summary = title.strip(), summary.strip()
        if not title or not summary:
            raise ValueError("A proposal needs a title and a summary of the problem, the fix, and the evidence")
        if not self.workspace.changed_files():
            raise ValueError("The workspace has no changes to propose")
        latest = self._latest_validation()
        fingerprint = self.workspace.fingerprint()
        if not latest or latest["fingerprint"] != fingerprint:
            raise ValueError("Validate the current version of the workspace first (files changed since the last validation)")
        if not latest["result"]["passed"]:
            raise ValueError(f"The last validation run {latest['result']['run_id']} did not pass: fix it before proposing")
        message = f"{title}\n\n{summary}\n\nValidated by Dagster run {latest['result']['run_id']} (job {EVAL_JOB})."
        commit = self.workspace.commit(message)
        return {"commit": commit[:12], "branch": self.workspace.branch, "validation_run": latest["result"]["run_id"]}

    def escalate(self, level: str, reason: str, change: str = "") -> Dict[str, Any]:
        """Record that the requested change needs a decision above the agent's level, instead of making it."""
        framework = load_framework()
        level, reason, change = level.strip().upper(), reason.strip(), change.strip()
        if level not in ESCALATION_LEVELS:
            raise ValueError(f"level must be one of {', '.join(ESCALATION_LEVELS)}: the level of the change you hand over")
        if not reason:
            raise ValueError("An escalation needs a reason: what was asked, why it is above your level, and who decides it")
        known = [item.id for item in framework.changes]
        if change and change not in known:
            raise ValueError(f"Unknown change id {change!r}. Change ids: {', '.join(known)}")
        record = {
            "level": level,
            "change": change,
            "reason": reason,
            "who_decides": framework.levels[level].who,
            "changed_files": self.workspace.changed_files(),
            "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
        path = escalation_path(self.workspace)
        path.write_text(json.dumps(read_escalations(self.workspace) + [record], indent=2), encoding="utf-8")
        return {"recorded": True, **record}
