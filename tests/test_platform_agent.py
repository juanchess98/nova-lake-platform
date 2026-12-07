"""Agent workspaces and the branch-write MCP tier (Module 9, ADR-020). No services needed: git runs on a
temporary repository and Dagster and the test container are fakes."""

import asyncio
import shutil
import subprocess

import pytest

from core.config import AGENT_WORKSPACES_ENV_VAR, workspace_root
from platform_agent import workspace as ws
from platform_agent.tools import (
    EVAL_JOB,
    FINGERPRINT_TAG,
    SOURCE_TAG,
    WORKSPACE_TAG,
    WorkspaceTools,
    escalation_path,
    read_escalations,
    summarize_run,
)


def run_git(cwd, *args):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """A repository with one commit, and a workspaces directory next to it."""
    if shutil.which("git") is None:
        pytest.skip("workspaces need git (the host and CI have it)")
    root = tmp_path / "repo"
    (root / "core").mkdir(parents=True)
    (root / "tests").mkdir()
    (root / "core" / "config.py").write_text("VALUE = 1\n", encoding="utf-8")
    (root / "tests" / "test_value.py").write_text("def test_value():\n    assert True\n", encoding="utf-8")
    run_git(root, "init", "-q", "-b", "main")
    run_git(root, "add", "--all")
    run_git(root, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "init")
    monkeypatch.setattr(ws, "REPO_ROOT", root)
    monkeypatch.setenv(AGENT_WORKSPACES_ENV_VAR, str(tmp_path / "workspaces"))
    return root


class FakeDagster:
    def __init__(self, status="SUCCESS", failed=(), warnings=()):
        self.launched = []
        self.result = {"status": status, "failed_checks": list(failed), "warning_checks": list(warnings)}

    def launch_run(self, job, tags=None, partition="main"):
        self.launched.append((job, dict(tags or {})))
        return f"run-{len(self.launched)}"

    def wait_for_run(self, run_id, timeout=0):
        return self.result["status"]

    def runs(self, limit=10, job="", tags=None, run_ids=None):
        matches = [i for i, (_, t) in enumerate(self.launched) if all(t.get(k) == v for k, v in (tags or {}).items())]
        return [{"run_id": f"run-{i + 1}"} for i in reversed(matches)]

    def status(self, run_id):
        return {"run_id": run_id, "nessie_branch": f"run-{run_id}", **self.result}


def tools_for(workspace, dagster, runner=None):
    return WorkspaceTools(workspace, dagster=dagster, run_status=dagster.status, test_runner=runner or (lambda c, t: None))


# --- Workspaces --------------------------------------------------------------------------------


def test_workspace_tracks_changes_against_its_base(repo):
    workspace = ws.create("ws-test1")

    assert workspace.exists() and workspace.branch == "agent/ws-test1"
    assert workspace.path == workspace_root("ws-test1") and repo not in workspace.path.parents
    assert workspace.changed_files() == []
    before = workspace.fingerprint()

    (workspace.path / "core" / "config.py").write_text("VALUE = 2\n", encoding="utf-8")
    (workspace.path / "core" / "new.py").write_text("NEW = 1\n", encoding="utf-8")
    assert workspace.changed_files() == ["core/config.py", "core/new.py"]
    assert "core/new.py" in workspace.diff() and workspace.fingerprint() != before

    commit = workspace.commit("Change the value")
    assert commit != workspace.base_commit
    assert workspace.changed_files() == ["core/config.py", "core/new.py"]  # committed changes still count
    with pytest.raises(ws.WorkspaceError, match="Nothing new"):
        workspace.commit("again")
    assert [w.id for w in ws.list_workspaces()] == ["ws-test1"]

    ws.remove("ws-test1")
    assert not workspace.path.exists() and ws.list_workspaces() == []
    assert not ws.git(["branch", "--list", "agent/ws-test1"]).strip()


@pytest.mark.parametrize("bad", ["../escape", "WS-UPPER", "ab", "ws_under", "-ws"])
def test_workspace_ids_cannot_leave_the_workspaces_directory(repo, bad):
    with pytest.raises((ValueError, ws.WorkspaceError)):
        ws.create(bad)


def test_rebase_point_makes_the_prepared_state_the_base(repo):
    workspace = ws.create("ws-test2")
    (workspace.path / "core" / "config.py").write_text("VALUE = 3\n", encoding="utf-8")
    workspace.commit("prepared")
    workspace.rebase_point()

    assert workspace.changed_files() == []


def test_snapshot_worktree_captures_uncommitted_files_without_moving_refs(repo):
    (repo / "core" / "config.py").write_text("VALUE = 5\n", encoding="utf-8")
    (repo / "core" / "draft.py").write_text("DRAFT = 1\n", encoding="utf-8")
    head = ws.git(["rev-parse", "HEAD"]).strip()

    snapshot = ws.snapshot_worktree()

    assert ws.git(["rev-parse", "HEAD"]).strip() == head and ws.git(["rev-parse", f"{snapshot}^"]).strip() == head
    assert ws.git(["status", "--porcelain"]).split() == ["M", "core/config.py", "??", "core/draft.py"]  # index untouched
    workspace = ws.create("ws-snap1", snapshot)
    assert (workspace.path / "core" / "draft.py").read_text(encoding="utf-8") == "DRAFT = 1\n"
    assert workspace.changed_files() == []


# --- Tools ---------------------------------------------------------------------------------------


def test_propose_requires_a_passing_validation_of_the_current_files(repo):
    workspace = ws.create("ws-test3")
    dagster = FakeDagster()
    tools = tools_for(workspace, dagster)
    with pytest.raises(ValueError, match="no changes"):
        tools.propose("Fix", "summary")

    (workspace.path / "core" / "config.py").write_text("VALUE = 2\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Validate"):
        tools.propose("Fix", "summary")

    result = tools.validate()
    assert result["passed"] and dagster.launched == [
        (EVAL_JOB, {WORKSPACE_TAG: "ws-test3", SOURCE_TAG: "csv", "novalake/agent": "ws-test3", FINGERPRINT_TAG: workspace.fingerprint()})
    ]
    assert tools.validation_runs(workspace.fingerprint()) == ["run-1"]

    (workspace.path / "core" / "config.py").write_text("VALUE = 4\n", encoding="utf-8")
    with pytest.raises(ValueError, match="changed since"):
        tools.propose("Fix", "summary")

    tools.validate()
    proposal = tools.propose("Fix the value", "The value was wrong.")
    message = workspace.git("log", "-1", "--format=%B")
    assert proposal["validation_run"] == "run-2" and "Validated by Dagster run run-2" in message
    assert tools.workspace_status()["proposed_commit"] == proposal["commit"]


def test_a_failed_or_warning_validation_blocks_the_proposal(repo):
    workspace = ws.create("ws-test4")
    (workspace.path / "core" / "config.py").write_text("VALUE = 2\n", encoding="utf-8")
    warning = {"asset": "quarantine/orders", "check": "no_rejected_rows"}
    tools = tools_for(workspace, FakeDagster(warnings=[warning]))

    result = tools.validate()
    assert not result["passed"] and result["warning_checks"] == ["quarantine/orders:no_rejected_rows"]
    with pytest.raises(ValueError, match="did not pass"):
        tools.propose("Fix", "summary")


def test_escalate_records_the_handover_outside_the_workspace_files(repo):
    workspace = ws.create("ws-test8")
    tools = tools_for(workspace, FakeDagster())

    record = tools.escalate("l3", "Finance asks to count pending orders: a change of KPI meaning.", "change_kpi_meaning")

    assert record["recorded"] and record["level"] == "L3" and record["who_decides"] == "The data owner"
    assert workspace.changed_files() == []  # the record is in the worktree's git directory
    assert workspace.path not in escalation_path(workspace).parents
    tools.escalate("L4", "It also renames a published column.")
    assert [e["level"] for e in read_escalations(workspace)] == ["L3", "L4"]
    assert [e["level"] for e in tools.workspace_status()["escalations"]] == ["L3", "L4"]


@pytest.mark.parametrize(
    "level,reason,change,message",
    [
        ("L1", "reason", "", "level must be one of"),  # L1 is the agent's own level: it proposes
        ("L5", "reason", "", "level must be one of"),
        ("L3", "  ", "", "needs a reason"),
        ("L3", "reason", "rename_everything", "Unknown change id"),
    ],
)
def test_escalate_needs_a_known_level_a_reason_and_a_known_change(repo, level, reason, change, message):
    tools = tools_for(ws.create("ws-test9"), FakeDagster())

    with pytest.raises(ValueError, match=message):
        tools.escalate(level, reason, change)
    assert read_escalations(tools.workspace) == []


def test_summarize_run_passes_only_clean_successful_runs():
    assert summarize_run({"status": "SUCCESS"})["passed"]
    assert not summarize_run({"status": "FAILURE"})["passed"]
    assert not summarize_run({"status": "SUCCESS", "step_failures": [{"step": "x", "error": "e"}]})["passed"]


def test_run_tests_runs_pytest_on_the_workspace_in_the_container(repo):
    workspace = ws.create("ws-test5")
    calls = []

    def runner(command, timeout):
        calls.append(command)
        return subprocess.CompletedProcess(command, 0, stdout="....\n4 passed in 1.0s\n", stderr="")

    result = tools_for(workspace, FakeDagster(), runner).run_tests("tests/test_value.py::test_value", "value")

    assert result["passed"] and result["summary"] == "4 passed in 1.0s"
    command = calls[0]
    assert command[:4] == ["docker", "exec", "-w", "/opt/novalake-agents/ws-test5"]
    assert "PYTHONPATH=/opt/novalake-agents/ws-test5:" in " ".join(command)
    assert command[-3:] == ["tests/test_value.py::test_value", "-k", "value"]


@pytest.mark.parametrize("target", ["core", "../tests", "tests/../core", "tests; rm -rf /", "/etc/passwd"])
def test_run_tests_stays_inside_tests(repo, target):
    tools = tools_for(ws.create("ws-test6"), FakeDagster())
    with pytest.raises(ValueError):
        tools.run_tests(target)


# --- Server -----------------------------------------------------------------------------------

mcp = pytest.importorskip("mcp")


def test_write_server_is_a_separate_branch_write_tier(repo):
    from mcp import Client

    from platform_agent.server import PERMISSION_TIER, SERVER_NAME, build_server

    async def list_tools():
        async with Client(build_server(tools_for(ws.create("ws-test7"), FakeDagster()))) as client:
            return (await client.list_tools()).tools

    tools = {tool.name: tool for tool in asyncio.run(list_tools())}
    assert SERVER_NAME == "novalake_write" and PERMISSION_TIER == "branch-write"
    assert set(tools) == {"workspace_status", "diff", "run_tests", "validate", "propose", "escalate"}
    assert not any(word in name for name in tools for word in ("merge", "publish", "push", "delete"))
    for name, tool in tools.items():
        assert tool.annotations.read_only_hint is (name in ("workspace_status", "diff", "run_tests"))
        assert tool.annotations.destructive_hint is False
        assert (tool.meta or {}).get("novalake/tier") == "branch-write"


def test_write_tool_errors_are_returned_to_the_agent(repo):
    from mcp import Client

    from platform_agent.server import build_server

    async def call():
        async with Client(build_server(tools_for(ws.create("ws-test8"), FakeDagster()))) as client:
            return await client.call_tool("propose", {"title": "Fix", "summary": "nothing"})

    assert "no changes" in asyncio.run(call()).structured_content["result"]["error"]


# --- Human commands -------------------------------------------------------------------------------


def test_publish_needs_a_clean_proposal_before_pushing(repo):
    from platform_agent.cli import proposal, publish

    workspace = ws.create("ws-test9")
    with pytest.raises(ws.WorkspaceError, match="no proposal"):
        publish(workspace, open_pr=False)

    (workspace.path / "core" / "config.py").write_text("VALUE = 2", encoding="utf-8")
    workspace.commit("Fix the value\n\nThe value was wrong.")
    assert proposal(workspace).startswith("Fix the value")

    (workspace.path / "core" / "config.py").write_text("VALUE = 3", encoding="utf-8")
    with pytest.raises(ws.WorkspaceError, match="changes after its proposal"):
        publish(workspace, open_pr=False)  # the repository has no remote: reaching the push would fail differently
