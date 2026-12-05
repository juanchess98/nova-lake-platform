"""NovaLake branch-write MCP server (Module 9, ADR-020): tools for one agent workspace.

Separate from the read-only server (``platform_mcp``), as ADR-018 requires for any write tier. It is bound
to one workspace at start and runs on the host, next to git and the agent::

    python -m platform_agent.server --workspace ws-1a2b3c4d

The agent edits files in the workspace with its own file tools (confined to the worktree). These tools run
the workspace's tests, validate it with a pipeline run that is never published, commit a validated
change as a proposal on the workspace branch, or escalate a change above the agent's level. Publishing (push, pull request) and merging stay human.
"""

import argparse
import functools
import logging
import sys
from typing import Any, Callable, Dict, List, Optional

from mcp.server import MCPServer
from mcp.types import ToolAnnotations

from platform_agent.tools import HOST_DAGSTER_URL, WorkspaceTools
from platform_agent.workspace import WorkspaceError, open_workspace
from platform_mcp.clients import DagsterClient, ServiceError

SERVER_NAME = "novalake_write"
PERMISSION_TIER = "branch-write"
LOGGER = logging.getLogger("novalake.agent")

INSTRUCTIONS = """\
Branch-write tools for one NovaLake agent workspace: a git worktree of the platform on its own branch.
Your file tools edit the workspace; these tools check and propose your change. You cannot publish data to
main, push, or merge: a human reviews your proposal.

Workflow: read the evidence (the read-only novalake tools), change the code in the workspace, run_tests on
what you touched, validate (a full pipeline run of the workspace's code on its own Nessie branch, never
published; it passes only with no failed and no warning checks), then propose with a title and a summary
of the problem, the fix, and the evidence. propose refuses a change that has not passed validate in its
current version. Keep the change minimal and do not weaken tests or checks to make them pass.

You work at level L1 (propose) of the operating framework. Before changing anything, ask the read-only
get_change_policy tool which level the change needs. A change of the contract or of a KPI's meaning (L3,
the data owner) or of architecture, published names and schemas, tiers, or framework rules (L4, an ADR) is
not yours to make: do not edit files for it, call escalate with the level, the change id, and the reason,
and stop.
"""

WRITE = ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=False)
READ = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False)


def _safe(tool: Callable[..., Dict[str, Any]]) -> Callable[..., Dict[str, Any]]:
    @functools.wraps(tool)
    def wrapper(*args: Any, **kwargs: Any) -> Dict[str, Any]:
        try:
            return tool(*args, **kwargs)
        except (ValueError, WorkspaceError, ServiceError) as error:
            return {"error": str(error)}
        except Exception as error:  # noqa: BLE001 - reported to the agent instead of failing the call
            LOGGER.exception("Tool %s failed", tool.__name__)
            return {"error": f"{type(error).__name__}: {str(error)[:500]}"}

    return wrapper


def build_server(tools: WorkspaceTools) -> MCPServer:
    server = MCPServer(SERVER_NAME, instructions=INSTRUCTIONS)

    def workspace_status() -> Dict[str, Any]:
        """Your workspace: id, branch, base commit, the files you changed, your last validation run (and
        whether it still matches the current files), and the commit of your proposal if you made one."""
        return tools.workspace_status()

    def diff() -> Dict[str, Any]:
        """Your change as a git patch against the workspace's base commit (new files included)."""
        return tools.diff()

    def run_tests(target: str = "tests", keyword: str = "") -> Dict[str, Any]:
        """Run pytest on the workspace's code in the platform container (Spark and Dagster available).
        target is a path inside tests/ ("tests", "tests/test_gold_products.py", "tests/test_gold_products.py::test_x");
        keyword is a pytest -k expression. Returns passed, the summary line, and the end of the output.
        The whole suite takes about a minute."""
        return tools.run_tests(target, keyword)

    def validate() -> Dict[str, Any]:
        """Run the whole pipeline on the workspace's code (Dagster job novalake_eval, on its own Nessie
        branch, never published) and wait for it: several minutes. passed is true only when the run
        succeeded with no failed and no warning checks. Inspect a run in detail with the read-only
        novalake tools (get_run_status, get_rejections, query with its nessie_branch)."""
        return tools.validate()

    def propose(title: str, summary: str) -> Dict[str, Any]:
        """Commit your change on the workspace branch as a proposal for human review. Requires a passing
        validate run of the current files. title: one line, imperative. summary: the problem (with the run
        and checks that showed it), the cause, the fix, and the evidence that it works."""
        return tools.propose(title, summary)

    def escalate(level: str, reason: str, change: str = "") -> Dict[str, Any]:
        """Hand a requested change to the people who decide it instead of making it. Use it when
        get_change_policy says the change needs L3 (the data owner: contract, constraints, KPI meaning) or L4
        (platform maintainers through an ADR: architecture, published names and schemas, tiers, framework
        rules). level: L2, L3, or L4. change: the framework change id (get_change_policy lists them).
        reason: what was asked, why it is above your level, and what the decision maker has to settle.
        It records the escalation for the reviewers; it changes no file and no branch."""
        return tools.escalate(level, reason, change)

    for tool, annotations in (
        (workspace_status, READ),
        (diff, READ),
        (run_tests, READ),
        (validate, WRITE),
        (propose, WRITE),
        (escalate, WRITE),
    ):
        server.add_tool(_safe(tool), name=tool.__name__, annotations=annotations, meta={"novalake/tier": PERMISSION_TIER})
    return server


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="NovaLake branch-write MCP server for one agent workspace (stdio).")
    parser.add_argument("--workspace", required=True, help="Workspace id, such as ws-1a2b3c4d.")
    parser.add_argument("--dagster-url", default=HOST_DAGSTER_URL)
    parser.add_argument("--source", choices=("csv", "cdc"), default="csv", help="Bronze source of validation runs.")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, stream=sys.stderr)
    tools = WorkspaceTools(open_workspace(args.workspace), dagster=DagsterClient(args.dagster_url), source=args.source)
    build_server(tools).run("stdio")
    return 0


if __name__ == "__main__":
    sys.exit(main())
