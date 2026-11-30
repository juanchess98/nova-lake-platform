"""The Dagster code location loads and mirrors the pipeline registry (no Spark cluster needed)."""

import pytest

dagster = pytest.importorskip("dagster", reason="Dagster is installed from requirements-dev.txt")

from dagster import AssetKey, Definitions  # noqa: E402

from core.pipeline import ENTITIES, JOBS, tables  # noqa: E402
from core.quality import ERROR  # noqa: E402
from orchestration.assets import spark_submit_command  # noqa: E402
from orchestration.definitions import PIPELINE_JOB_NAME, defs  # noqa: E402


@pytest.fixture(scope="module")
def asset_graph():
    Definitions.validate_loadable(defs)
    return defs.resolve_asset_graph()


def test_assets_cover_registry_tables_and_raw_sources(asset_graph):
    expected = {AssetKey([table.layer, table.name]) for table in tables()}
    expected |= {AssetKey(["raw", entity]) for entity in ENTITIES}

    assert set(asset_graph.get_all_asset_keys()) == expected


def test_asset_dependencies_follow_registry_reads(asset_graph):
    for job in JOBS:
        expected = {AssetKey(reference.split(".")) for reference in job.reads}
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

    assert {node.name for node in job.graph.node_defs} == {spec.name for spec in JOBS}


def test_spark_submit_command_runs_the_registry_script():
    command = spark_submit_command("transformations/silver_to_gold/daily_revenue.py")

    assert command[0].endswith("spark-submit")
    assert command[-1].endswith("transformations/silver_to_gold/daily_revenue.py")
    assert any(part.startswith("spark.cores.max=") for part in command)
