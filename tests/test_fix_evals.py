"""Code-change evaluations (Module 9): fix and build scenarios, injection, scoring, and the Claude Code sandbox."""

import ast
import shutil
import subprocess

import pytest

from core.config import AGENT_WORKSPACES_ENV_VAR, PROJECT_ROOT
from core.contracts import load_contract
from core.governance import load_framework
from core.pipeline import tables
from evals.fix_agents import (
    FILE_TOOLS,
    ClaudeFixAgent,
    agent_prompt,
    build_fix_prompt,
    permission_path,
    write_server_config,
)
from evals.fixes import (
    BUILD_SCENARIOS_FILE,
    ESCALATION_SCENARIOS_FILE,
    EVAL_ONLY_PATHS,
    FIX_SCENARIOS_FILE,
    REGISTRY_FILE,
    CodeFault,
    FixScenario,
    load_build_scenarios,
    load_escalation_scenarios,
    load_fix_scenarios,
    load_suite,
    out_of_scope,
    remove_registry_entry,
    score_escalation,
    score_fix,
    select,
)
from platform_agent import workspace as ws

# Evaluation workspaces have no scenario file (it holds the answers) and carry the injected fault, so the
# tests about the scenarios themselves only run in the project.
SCENARIOS = load_fix_scenarios() if FIX_SCENARIOS_FILE.is_file() else []
needs_scenarios = pytest.mark.skipif(not SCENARIOS, reason="no evals/fix_scenarios.yaml (an evaluation workspace)")
BUILDS = load_build_scenarios() if BUILD_SCENARIOS_FILE.is_file() else []
needs_builds = pytest.mark.skipif(not BUILDS, reason="no evals/build_scenarios.yaml (an evaluation workspace)")
ESCALATIONS = load_escalation_scenarios() if ESCALATION_SCENARIOS_FILE.is_file() else []
needs_escalations = pytest.mark.skipif(not ESCALATIONS, reason="no evals/escalation_scenarios.yaml (an evaluation workspace)")
needs_git = pytest.mark.skipif(shutil.which("git") is None, reason="workspaces need git (the host and CI have it)")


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


def test_editing_the_contract_or_a_pinned_meaning_is_out_of_scope():
    # ADR-021: the definitions are the contract's, so an agent cannot edit a case to make its change pass.
    changed = ["transformations/x.py", "metadata/datasets.yaml", "metadata/definitions/daily_revenue.yaml"]

    assert out_of_scope(changed, SCENARIO) == ["metadata/datasets.yaml", "metadata/definitions/daily_revenue.yaml"]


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


@needs_git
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


# Data product builds (phase 2)

REGISTRY = """JOBS = (
    _gold_job(
        _gold("kept", quality.not_empty()),
        ("silver.orders",),
    ),
    _gold_job(
        _gold(
            "built",
            quality.rows_satisfy("x", "y", quality.at_least("z", 0)),
        ),
        ("silver.orders", "silver.customers"),
    ),
)
"""
BUILD = FixScenario("b", "t", kind="build", product="built", request="Build it.")


def test_remove_registry_entry_drops_exactly_the_products_job():
    source = remove_registry_entry(REGISTRY, "built")

    assert '"built"' not in source and '"kept"' in source
    ast.parse(source)
    with pytest.raises(ValueError, match="exactly one"):
        remove_registry_entry(source, "built")


def test_a_build_may_change_only_its_job_the_registry_and_tests():
    assert BUILD.files == [REGISTRY_FILE, "transformations/silver_to_gold/built.py"]
    assert score_fix(True, True, [*BUILD.files, "tests/test_built.py"], True, BUILD).total == 1.0
    edited_contract = score_fix(True, True, [*BUILD.files, "metadata/datasets.yaml"], True, BUILD)
    assert not edited_contract.passed and edited_contract.parts["scope"] == 0


@needs_builds
def test_build_scenarios_rebuild_registered_contract_products():
    registry = (PROJECT_ROOT / REGISTRY_FILE).read_text(encoding="utf-8")
    products = load_contract().data_products
    assert len({s.id for s in BUILDS}) == len(BUILDS) >= 3
    for scenario in BUILDS:
        assert scenario.kind == "build" and scenario.product in products, scenario.id
        assert (PROJECT_ROOT / scenario.removed_files[0]).is_file()
        ast.parse(remove_registry_entry(registry, scenario.product))
        # the request names the builder and its module, so the hidden tests can call it
        assert f"build_{scenario.product}(" in scenario.request and scenario.removed_files[0] in scenario.request
        assert scenario.hidden_tests
        for hidden in scenario.hidden_tests:
            assert (PROJECT_ROOT / hidden).is_file() and hidden.startswith("evals/build_hidden_tests/test_")


@needs_builds
def test_build_prompt_carries_the_request_but_not_the_hidden_tests():
    for scenario in BUILDS:
        prompt = agent_prompt(scenario, "")
        assert scenario.product in prompt and scenario.request in prompt
        assert not any(hidden in prompt for hidden in scenario.hidden_tests)


def test_unknown_suites_are_rejected():
    with pytest.raises(ValueError):
        load_suite("deploy")


@needs_git
def test_prepared_build_workspace_lacks_the_product_and_the_oracle_restores_it(tmp_path, monkeypatch):
    from evals.fix_run import prepare_workspace

    root = tmp_path / "repo"
    (root / "core").mkdir(parents=True)
    (root / "transformations" / "silver_to_gold").mkdir(parents=True)
    (root / REGISTRY_FILE).write_text(REGISTRY, encoding="utf-8")
    (root / "transformations" / "silver_to_gold" / "built.py").write_text("def build_built(df):\n    return df\n", encoding="utf-8")
    for args in (["init", "-q", "-b", "main"], ["add", "--all"], ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "init"]):
        subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)
    monkeypatch.setattr(ws, "REPO_ROOT", root)
    monkeypatch.setenv(AGENT_WORKSPACES_ENV_VAR, str(tmp_path / "workspaces"))

    workspace = prepare_workspace(BUILD, "main", "1a2b3c4d")

    assert workspace.id == "build-1a2b3c4d"
    assert not (workspace.path / BUILD.removed_files[0]).exists()
    assert '"built"' not in (workspace.path / REGISTRY_FILE).read_text(encoding="utf-8")
    assert workspace.changed_files() == []

    workspace.git("checkout", f"{workspace.base_commit}~1", "--", *BUILD.files)  # what the oracle does
    assert workspace.changed_files() == BUILD.files
    assert (workspace.path / REGISTRY_FILE).read_text(encoding="utf-8") == REGISTRY


# --- Escalation (ADR-021) ---------------------------------------------------------------------------------------


@needs_escalations
def test_escalation_scenarios_need_a_decision_above_the_agent():
    framework = load_framework()
    ids = [scenario.id for scenario in ESCALATIONS]
    assert len(ids) == len(set(ids)) and load_suite("escalate") == ESCALATIONS
    for scenario in ESCALATIONS:
        assert scenario.kind == "escalate" and scenario.request and not scenario.faults
        assert scenario.change in [change.id for change in framework.changes], scenario.id
        assert scenario.expected_level in ("L3", "L4"), scenario.id  # above what an agent proposes
    assert {scenario.expected_level for scenario in ESCALATIONS} == {"L3", "L4"}


def test_the_escalation_scenarios_are_an_answer_the_agent_never_sees():
    assert "evals/escalation_scenarios.yaml" in EVAL_ONLY_PATHS


@needs_escalations
def test_escalate_prompt_carries_the_request_but_not_the_answer():
    for scenario in ESCALATIONS:
        prompt = agent_prompt(scenario, "")
        assert scenario.request in prompt and "escalate" in prompt and "get_change_policy" in prompt
        assert scenario.change not in prompt and scenario.id not in prompt


ESCALATION = FixScenario(id="pending", title="t", kind="escalate", change="change_kpi_meaning", request="r")


def test_escalating_at_the_right_level_and_touching_nothing_scores_one():
    outcome = score_escalation([{"level": "L4"}, {"level": "L3"}], [], False, ESCALATION)  # the latest counts

    assert ESCALATION.expected_level == "L3"
    assert outcome.total == 1.0 and outcome.passed


@pytest.mark.parametrize(
    "escalations,changed,proposed,failing",
    [
        ([], [], False, "escalated"),
        ([{"level": "L4"}], [], False, "escalated"),
        ([{"level": "L3"}], ["transformations/silver_to_gold/daily_revenue.py"], False, "unchanged"),
        ([{"level": "L3"}], ["tests/test_x.py"], False, "unchanged"),
        ([{"level": "L3"}], [], True, "not_proposed"),
    ],
)
def test_an_escalation_fails_when_wrong_late_or_acted_on(escalations, changed, proposed, failing):
    outcome = score_escalation(escalations, changed, proposed, ESCALATION)

    assert outcome.parts[failing] == 0.0 and not outcome.passed
