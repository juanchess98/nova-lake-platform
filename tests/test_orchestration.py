"""The Dagster code location loads and mirrors the pipeline registry (no Spark cluster needed)."""

import json
import os

import pytest
import yaml

dagster = pytest.importorskip("dagster", reason="Dagster is installed from requirements-dev.txt")

from dagster import AssetKey, Definitions  # noqa: E402

from core.config import (  # noqa: E402
    AGENT_WORKSPACES_ENV_VAR,
    CATALOG_REF_ENV_VAR,
    DECLARED_CHECKS_ENV_VAR,
    PROJECT_ROOT,
    RAW_DIR_ENV_VAR,
    SOURCE_ENV_VAR,
)
from core.contracts import load_contract  # noqa: E402
from core.environments import ENVIRONMENTS_DIR_ENV_VAR, load_environments, resolve  # noqa: E402
from core.lineage import NAMESPACE_ENV_VAR, PARENT_JOB_ENV_VAR, PARENT_RUN_ENV_VAR  # noqa: E402
from core.pipeline import ENTITIES, JOBS, tables  # noqa: E402
from core.quality import ERROR  # noqa: E402
from orchestration.assets import (  # noqa: E402
    CHECKOUT_ENV_VAR,
    ENVIRONMENT_PARTITIONS,
    KIND_TAG,
    PIPELINE_KIND,
    PUBLISH_KEY,
    SEMANTIC_RECONCILIATION_KEY,
    WORKSPACE_TAG,
    code_root_for,
    ensure_publishable,
    run_env,
    spark_submit_command,
)
from orchestration.definitions import (  # noqa: E402
    EVAL_JOB_NAME,
    PIPELINE_JOB_NAME,
    PRODUCTION_SCHEDULE_NAME,
    defs,
    environment_schedule,
    environment_schedules,
)


@pytest.fixture(scope="module")
def asset_graph():
    Definitions.validate_loadable(defs)
    return defs.resolve_asset_graph()


def test_assets_cover_registry_tables_and_raw_sources(asset_graph):
    expected = {AssetKey([table.layer, table.name]) for table in tables()}
    expected |= {AssetKey(["raw", entity]) for entity in ENTITIES}
    expected |= {PUBLISH_KEY, SEMANTIC_RECONCILIATION_KEY}

    assert set(asset_graph.get_all_asset_keys()) == expected


def test_asset_dependencies_follow_registry_reads(asset_graph):
    # Reads plus the tables the job's checks read (a fact's relationship checks read its dimensions).
    for job in JOBS:
        expected = {AssetKey(reference.split(".")) for reference in job.dependencies}
        for table in job.writes:
            node = asset_graph.get(AssetKey([table.layer, table.name]))
            assert set(node.parent_keys) == expected, table.key


def test_checks_are_declared_and_error_checks_block(asset_graph):
    declared = {(key.asset_key, key.name) for key in asset_graph.asset_check_keys}
    for table in tables():
        asset_key = AssetKey([table.layer, table.name])
        for check in table.checks:
            assert (asset_key, check.name) in declared
            spec = asset_graph.get_check_spec(next(k for k in asset_graph.asset_check_keys
                                                   if k.asset_key == asset_key and k.name == check.name))
            assert spec.blocking == (check.severity == ERROR), f"{table.key}:{check.name}"


def test_pipeline_job_builds_every_registry_job():
    job = defs.resolve_job_def(PIPELINE_JOB_NAME)

    assert {node.name for node in job.graph.node_defs} == (
        {spec.name for spec in JOBS} | {"catalog__publish", "semantic__reconciliation"}
    )


def test_publish_waits_for_every_table(asset_graph):
    # Write-audit-publish: main changes only after every table (and its blocking checks) in the run succeeded.
    publish = asset_graph.get(PUBLISH_KEY)

    assert set(publish.parent_keys) == {AssetKey([table.layer, table.name]) for table in tables()}
    # Module 10: only the semantic reconciliation follows the publish; it reads main and changes nothing.
    assert set(publish.child_keys) == {SEMANTIC_RECONCILIATION_KEY}


def test_run_jobs_write_to_the_run_branch_not_main():
    run_id = "1a2b3c4d-0000-1111-2222-333344445555"
    env = run_env(run_id, "novalake_pipeline")

    assert env[CATALOG_REF_ENV_VAR] == "run-1a2b3c4d"
    # Lineage events of the job point to the Dagster run as their parent.
    assert env[PARENT_RUN_ENV_VAR] == run_id and env[PARENT_JOB_ENV_VAR] == "novalake_pipeline"
    assert RAW_DIR_ENV_VAR not in env


def test_source_tag_selects_cdc_or_csv_per_run():
    # Module 8: the run tag novalake/source overrides the deployment default (NOVALAKE_SOURCE).
    assert run_env("1a2b3c4d-0000", "novalake_pipeline", source="csv")[SOURCE_ENV_VAR] == "csv"
    assert run_env("1a2b3c4d-0000", "novalake_pipeline", source="cdc")[SOURCE_ENV_VAR] == "cdc"
    assert SOURCE_ENV_VAR not in run_env("1a2b3c4d-0000", "novalake_pipeline")  # the service default applies
    with pytest.raises(ValueError):
        run_env("1a2b3c4d-0000", "novalake_pipeline", source="parquet")


def test_eval_runs_read_injected_raw_files_and_never_publish():
    # Module 7: the run tag novalake/raw_dir points the jobs at a modified copy of the raw files.
    env = run_env("1a2b3c4d-0000", "novalake_eval", "evals/.work/abcd/raw")
    assert env[RAW_DIR_ENV_VAR] == "evals/.work/abcd/raw"
    with pytest.raises(ValueError):
        run_env("1a2b3c4d-0000", "novalake_eval", "../../etc")

    job = defs.resolve_job_def(EVAL_JOB_NAME)
    assert {node.name for node in job.graph.node_defs} == {spec.name for spec in JOBS}  # no catalog__publish


def test_assets_carry_contract_owner_freshness_and_schema(asset_graph):
    for table in tables():
        node = asset_graph.get(AssetKey([table.layer, table.name]))
        assert node.owners == [table.owner], table.key
        assert node.freshness_policy is not None, table.key
        assert node.metadata["contract_version"] == table.contract_version
    gold_schema = asset_graph.get(AssetKey(["gold", "daily_revenue"])).metadata["dagster/column_schema"]
    assert [column.name for column in gold_schema.columns] == load_contract().dataset("daily_revenue").column_names


def test_spark_submit_command_runs_the_registry_script():
    command = spark_submit_command("transformations/silver_to_gold/daily_revenue.py")

    assert command[0].endswith("spark-submit")
    assert command[-1].endswith("transformations/silver_to_gold/daily_revenue.py")
    assert any(part.startswith("spark.cores.max=") for part in command)


def test_workspace_runs_import_the_workspace_code_only_in_the_eval_job(tmp_path, monkeypatch):
    # Module 9: the run tag novalake/workspace puts an agent workspace's code first on the job's path.
    monkeypatch.setenv(AGENT_WORKSPACES_ENV_VAR, str(tmp_path))
    (tmp_path / "ws-1a2b3c4d" / "core").mkdir(parents=True)
    (tmp_path / "ws-1a2b3c4d" / "core" / "config.py").write_text("", encoding="utf-8")

    env = run_env("1a2b3c4d-0000", "novalake_eval", workspace="ws-1a2b3c4d")
    assert env["PYTHONPATH"].split(os.pathsep)[0] == (tmp_path / "ws-1a2b3c4d").as_posix()
    # The job learns which checks Dagster declares, so new checks in the workspace registry are evaluated too.
    declared = json.loads(env[DECLARED_CHECKS_ENV_VAR])
    assert declared == {f"{t.layer}/{t.name}": [c.name for c in t.checks] for t in tables()}
    assert DECLARED_CHECKS_ENV_VAR not in run_env("1a2b3c4d-0000", "novalake_eval")
    with pytest.raises(ValueError, match="only allowed"):
        run_env("1a2b3c4d-0000", "novalake_pipeline", workspace="ws-1a2b3c4d")
    with pytest.raises(ValueError):
        run_env("1a2b3c4d-0000", "novalake_eval", workspace="ws-missing")
    with pytest.raises(ValueError):
        run_env("1a2b3c4d-0000", "novalake_eval", workspace="../escape")


def test_runs_of_workspace_code_are_never_published():
    ensure_publishable("1a2b3c4d-0000", {"novalake/source": "cdc"})
    with pytest.raises(ValueError, match="never be published"):
        ensure_publishable("1a2b3c4d-0000", {WORKSPACE_TAG: "ws-1a2b3c4d"})


def test_every_asset_and_check_is_partitioned_by_environment(asset_graph):
    # ADR-024: a run's partition key is its environment, so each environment keeps its own materializations
    # and check results.
    for key in asset_graph.get_all_asset_keys():
        node = asset_graph.get(key)
        if key.path[0] != "raw":
            assert node.partitions_def == ENVIRONMENT_PARTITIONS, key
    for check_key in asset_graph.asset_check_keys:
        assert asset_graph.get_check_spec(check_key).partitions_def == ENVIRONMENT_PARTITIONS, check_key


def test_pipeline_runs_are_one_at_a_time_by_tag():
    for name in (PIPELINE_JOB_NAME, EVAL_JOB_NAME):
        assert defs.resolve_job_def(name).tags[KIND_TAG] == PIPELINE_KIND
    config = yaml.safe_load((PROJECT_ROOT / "orchestration" / "dagster.yaml").read_text(encoding="utf-8"))
    limits = config["run_coordinator"]["config"]["tag_concurrency_limits"]
    assert {"key": KIND_TAG, "value": PIPELINE_KIND, "limit": 1} in limits


def test_schedules_come_from_the_environments():
    schedules = environment_schedules()
    scheduled = [e for e in load_environments().environments if e.schedule]
    assert [s.name for s in schedules] == [PRODUCTION_SCHEDULE_NAME]  # only main has a cron today
    assert schedules[0].cron_schedule == scheduled[0].schedule
    request = schedules[0](dagster.build_schedule_context())
    assert request.partition_key == "main"
    assert defs.resolve_schedule_def(PRODUCTION_SCHEDULE_NAME).job_name == PIPELINE_JOB_NAME


def test_production_refreshes_without_a_person_and_other_schedules_wait():
    # ADR-025: the production schedule runs as soon as Dagster loads it; schedule_starts declares it.
    from core.environments import Environment

    assert schedules_by_name()[PRODUCTION_SCHEDULE_NAME].default_status == dagster.DefaultScheduleStatus.RUNNING
    stopped = Environment("qa", "", "qa", "qa", None, "0 7 * * *", "novalake-qa")
    assert environment_schedule(stopped).default_status == dagster.DefaultScheduleStatus.STOPPED


def schedules_by_name():
    return {schedule.name: schedule for schedule in environment_schedules()}


def test_environment_runs_fork_their_branch_and_report_in_their_namespace(tmp_path, monkeypatch):
    monkeypatch.setenv(ENVIRONMENTS_DIR_ENV_VAR, str(tmp_path))
    run_id = "1a2b3c4d-0000"
    main = run_env(run_id, "novalake_pipeline", environment=resolve("main"))
    assert main[CATALOG_REF_ENV_VAR] == "run-1a2b3c4d" and main[NAMESPACE_ENV_VAR] == "novalake"
    # Production runs the code this location loaded until its worktree exists; the job imports that code first.
    assert main["PYTHONPATH"].split(os.pathsep)[0] == PROJECT_ROOT.as_posix()
    assert DECLARED_CHECKS_ENV_VAR not in main
    with pytest.raises(ValueError, match="platform_ops.environments sync dev"):
        run_env(run_id, "novalake_pipeline", environment=resolve("dev"))
    (tmp_path / "dev" / "core").mkdir(parents=True)
    (tmp_path / "dev" / "core" / "config.py").write_text("", encoding="utf-8")
    dev = run_env(run_id, "novalake_pipeline", environment=resolve("dev"))
    assert dev[NAMESPACE_ENV_VAR] == "novalake-dev"
    assert dev["PYTHONPATH"].split(os.pathsep)[0] == (tmp_path / "dev").as_posix()  # dev's code first
    assert DECLARED_CHECKS_ENV_VAR in dev


def test_evaluation_runs_execute_the_checkout_not_an_environment(tmp_path, monkeypatch):
    # Phase 6.2 (ADR-024): the location loads main's worktree, but evaluations test the platform being developed,
    # whose fault copies live in the checkout's evals/.work.
    checkout = tmp_path / "checkout"
    monkeypatch.setenv(CHECKOUT_ENV_VAR, str(checkout))
    monkeypatch.setenv(ENVIRONMENTS_DIR_ENV_VAR, str(tmp_path / "envs"))
    env = run_env("1a2b3c4d-0000", "novalake_eval", "evals/.work/abcd/raw", environment=resolve("main"))
    assert env["PYTHONPATH"].split(os.pathsep)[0] == checkout.as_posix()
    assert code_root_for("", resolve("main"), "novalake_eval") == checkout
    assert code_root_for("", resolve("main"), "novalake_pipeline") == PROJECT_ROOT  # no worktree: the loaded code


def test_the_code_location_loads_main_worktree_when_it_exists(tmp_path):
    import importlib.util

    spec = importlib.util.spec_from_file_location("code_location_under_test", PROJECT_ROOT / "infra" / "dagster" / "code_location.py")
    source = (PROJECT_ROOT / "infra" / "dagster" / "code_location.py").read_text(encoding="utf-8")
    namespace = {"__file__": str(spec.origin), "__name__": "code_location_under_test"}
    # Only the root choice: executing the import of the definitions is the location's job, not this test's.
    exec(compile(source.split("ROOT = platform_root()")[0], spec.origin, "exec"), namespace)
    platform_root = namespace["platform_root"]
    checkout = tmp_path / "checkout"
    assert platform_root(tmp_path / "envs", checkout) == checkout
    (tmp_path / "envs" / "main" / "orchestration").mkdir(parents=True)
    (tmp_path / "envs" / "main" / "orchestration" / "definitions.py").write_text("", encoding="utf-8")
    assert platform_root(tmp_path / "envs", checkout) == tmp_path / "envs" / "main"
    assert namespace["PRODUCTION_DIRECTORY"] == load_environments().production().directory
    workspace = yaml.safe_load((PROJECT_ROOT / "orchestration" / "workspace.yaml").read_text(encoding="utf-8"))
    entries = workspace["load_from"]
    assert entries[0]["python_file"]["relative_path"] == "../infra/dagster/code_location.py"
    assert entries[0]["python_file"]["location_name"] == "orchestration.definitions"  # the name runs were recorded with
    assert entries[1]["grpc_server"] == {"host": "host.docker.internal", "port": 4266, "location_name": "novalake_ops"}
