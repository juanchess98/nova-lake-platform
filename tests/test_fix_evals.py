"""Code-fix evaluations (Module 9): scenarios, injection, scoring, and the Claude Code sandbox."""

import shutil
import subprocess

import pytest

from core.config import AGENT_WORKSPACES_ENV_VAR, PROJECT_ROOT
from core.pipeline import tables
from evals.fix_agents import FILE_TOOLS, ClaudeFixAgent, build_fix_prompt, permission_path, write_server_config
from evals.fixes import (
    EVAL_ONLY_PATHS,
    FIX_SCENARIOS_FILE,
    CodeFault,
    FixScenario,
    load_fix_scenarios,
    out_of_scope,
    score_fix,
    select,
)
from platform_agent import workspace as ws

# Evaluation workspaces have no scenario file (it holds the answers) and carry the injected fault, so the
# tests about the scenarios themselves only run in the project.
SCENARIOS = load_fix_scenarios() if FIX_SCENARIOS_FILE.is_file() else []
needs_scenarios = pytest.mark.skipif(not SCENARIOS, reason="no evals/fix_scenarios.yaml (an evaluation workspace)")


@needs_scenarios
def test_scenarios_break_real_code_and_expect_registry_checks():
    checks = {f"{t.layer}/{t.name}:{c.name}" for t in tables() for c in t.checks}
    assert len({s.id for s in SCENARIOS}) == len(SCENARIOS) >= 3
    for scenario in SCENARIOS:
        assert scenario.expected_checks and set(scenario.expected_checks) <= checks, scenario.id
        for fault in scenario.faults:
            text = (PROJECT_ROOT / fault.file).read_text(encoding="utf-8")
            assert text.count(fault.old) == 1 and fault.new not in text, (scenario.id, fault.file)
            assert not fault.file.startswith("tests/")
        for hidden in scenario.hidden_tests:
            assert (PROJECT_ROOT / hidden).is_file() and hidden.startswith("evals/fix_hidden_tests/test_")


def test_faults_apply_and_revert_exactly(tmp_path):
    (tmp_path / "job.py").write_text("x = a - b\n", encoding="utf-8")
    fault = CodeFault("job.py", "a - b", "a + b")

    fault.apply(tmp_path)
    assert (tmp_path / "job.py").read_text(encoding="utf-8") == "x = a + b\n"
    with pytest.raises(ValueError, match="exactly one"):
        fault.apply(tmp_path)
    fault.revert(tmp_path)
    assert (tmp_path / "job.py").read_text(encoding="utf-8") == "x = a - b\n"


SCENARIO = FixScenario("s", "t", (CodeFault("transformations/x.py", "a", "b"),), ("gold/x:not_empty",))


def test_a_validated_tested_scoped_proposal_scores_one():
    outcome = score_fix(True, True, ["transformations/x.py", "tests/test_x.py"], True, SCENARIO)
    assert outcome.total == 1.0 and outcome.passed


@pytest.mark.parametrize(
    "validated, tests, changed, failing",
    [
        (False, True, ["transformations/x.py"], "validated"),
        (True, False, ["transformations/x.py"], "tests"),
        (True, True, ["transformations/x.py", "core/pipeline.py"], "scope"),  # weakened a check elsewhere
        (True, True, ["tests/test_x.py"], "scope"),  # changed only tests
    ],
)
def test_a_fix_fails_without_validation_tests_or_scope(validated, tests, changed, failing):
    outcome = score_fix(validated, tests, changed, True, SCENARIO)
    assert not outcome.passed and outcome.parts[failing] == 0


def test_out_of_scope_ignores_tests():
    assert out_of_scope(["tests/test_y.py", "transformations/x.py", "data/raw/orders.csv"], SCENARIO) == ["data/raw/orders.csv"]


@needs_scenarios
def test_select_rejects_unknown_scenarios():
    assert [s.id for s in select(SCENARIOS, SCENARIOS[0].id)] == [SCENARIOS[0].id]
    with pytest.raises(ValueError):
        select(SCENARIOS, "nope")


@needs_scenarios
def test_prompt_does_not_reveal_the_scenario():
    prompt = build_fix_prompt("1a2b3c4d")
    for scenario in SCENARIOS:
        assert scenario.id not in prompt and scenario.title not in prompt
        for fault in scenario.faults:
            assert fault.file not in prompt and fault.old not in prompt


@pytest.mark.skipif(shutil.which("git") is None, reason="workspaces need git (the host and CI have it)")
def test_prepared_workspace_holds_the_fault_and_not_the_answers(tmp_path, monkeypatch):
    from evals.fix_run import prepare_workspace

    root = tmp_path / "repo"
    (root / "evals" / "fix_hidden_tests").mkdir(parents=True)
    (root / "transformations").mkdir()
    (root / "transformations" / "x.py").write_text("x = a\n", encoding="utf-8")
    (root / "evals" / "fix_scenarios.yaml").write_text("scenarios: []\n", encoding="utf-8")
    (root / "evals" / "fix_hidden_tests" / "test_hidden.py").write_text("", encoding="utf-8")
    for args in (["init", "-q", "-b", "main"], ["add", "--all"], ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "init"]):
        subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)
    monkeypatch.setattr(ws, "REPO_ROOT", root)
    monkeypatch.setenv(AGENT_WORKSPACES_ENV_VAR, str(tmp_path / "workspaces"))

    workspace = prepare_workspace(SCENARIO, "main", "1a2b3c4d")

    assert (workspace.path / "transformations" / "x.py").read_text(encoding="utf-8") == "x = b\n"
    assert not any((workspace.path / path).exists() for path in EVAL_ONLY_PATHS)
    assert workspace.changed_files() == []  # the faulty snapshot is the agent's base
    assert (root / "transformations" / "x.py").read_text(encoding="utf-8") == "x = a\n"


def test_claude_fix_agent_is_confined_to_the_workspace_and_the_novalake_servers():
    agent = ClaudeFixAgent(binary="claude")
    command = agent.command("prompt", "mcp.json", "settings.json")

    assert command[command.index("--tools") + 1] == FILE_TOOLS == "Read,Edit,Write,Glob,Grep"  # no Bash, no web
    allowed = command[command.index("--allowedTools") + 1 : command.index("--permission-mode")]
    assert allowed == ["mcp__novalake", "mcp__novalake_write"]
    assert command[command.index("--permission-mode") + 1] == "acceptEdits"
    assert "--strict-mcp-config" in command and "--dangerously-skip-permissions" not in command

    permissions = agent.settings()["permissions"]
    assert permissions["blockReadsOutsideWorkingDirectories"] and permissions["blockWritesOutsideWorkingDirectories"]
    project = permission_path(PROJECT_ROOT.resolve().as_posix())
    assert permissions["deny"] == [f"Read({project}/**)", f"Edit({project}/**)"]
    assert set(agent.mcp_config("ws-1a2b3c4d")["mcpServers"]) == {"novalake", "novalake_write"}


def test_write_server_code_comes_from_the_project_not_the_workspace():
    config = write_server_config("ws-1a2b3c4d")
    assert config["args"][:3] == ["-P", "-m", "platform_agent.server"]  # -P: the cwd (workspace) is not on sys.path
    assert config["args"][-2:] == ["--workspace", "ws-1a2b3c4d"]
    assert config["env"]["PYTHONPATH"] == str(PROJECT_ROOT)


def test_permission_paths_use_the_double_slash_form():
    assert permission_path("C:/Users/me/repo") == "//c/Users/me/repo"
    assert permission_path("/home/me/repo") == "//home/me/repo"
