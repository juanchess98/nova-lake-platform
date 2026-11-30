"""Dagster assets generated from the pipeline registry in ``core/pipeline.py``.

Each registry job becomes one ``multi_asset`` (a Silver job materializes both its Silver and
quarantine tables). The asset body runs the unchanged job script with ``spark-submit`` through
Dagster Pipes; the job reports materialization metadata and check results back to Dagster.
ERROR-severity checks are blocking, so a failed check stops downstream assets in the same run.
"""

import os
from typing import List

from dagster import (
    AssetCheckSpec,
    AssetExecutionContext,
    AssetKey,
    AssetsDefinition,
    AssetSpec,
    PipesSubprocessClient,
    multi_asset,
)

from core.config import PROJECT_ROOT
from core.pipeline import ENTITIES, JOBS, JobSpec, TableSpec
from core.quality import ERROR

SPARK_SUBMIT = "/opt/spark/bin/spark-submit"


def table_key(table: TableSpec) -> AssetKey:
    return AssetKey([table.layer, table.name])


def dependency_key(reference: str) -> AssetKey:
    layer, name = reference.split(".")
    return AssetKey([layer, name])


def spark_submit_command(script: str) -> List[str]:
    """Submit one job in client mode. Each run gets a share of the cluster so assets can run in parallel."""
    return [
        SPARK_SUBMIT,
        "--master",
        os.getenv("NOVALAKE_SPARK_MASTER", "spark://spark-master:7077"),
        "--conf",
        f"spark.cores.max={os.getenv('NOVALAKE_SPARK_CORES_PER_RUN', '4')}",
        (PROJECT_ROOT / script).as_posix(),
    ]


def raw_source_specs() -> List[AssetSpec]:
    """Raw CSV files are external assets: Dagster tracks them as lineage roots but does not build them."""
    return [
        AssetSpec(
            AssetKey(["raw", entity]),
            description=f"Synthetic source file data/raw/{entity}.csv (scripts/data_generator).",
            group_name="raw",
            kinds={"csv"},
        )
        for entity in ENTITIES
    ]


def build_job_asset(job: JobSpec) -> AssetsDefinition:
    specs = [
        AssetSpec(
            table_key(table),
            deps=[dependency_key(reference) for reference in job.reads],
            description=table.description,
            group_name=table.layer,
            kinds={"spark", "iceberg"},
            metadata={"table": f"novalake.{table.layer}.{table.name}", "script": job.script},
        )
        for table in job.writes
    ]
    check_specs = [
        AssetCheckSpec(
            check.name,
            asset=table_key(table),
            description=check.description,
            blocking=check.severity == ERROR,
        )
        for table in job.writes
        for check in table.checks
    ]

    @multi_asset(name=job.name, specs=specs, check_specs=check_specs)
    def _job_asset(context: AssetExecutionContext, pipes_subprocess_client: PipesSubprocessClient):
        return pipes_subprocess_client.run(
            context=context,
            command=spark_submit_command(job.script),
            cwd=str(PROJECT_ROOT),
        ).get_results()

    return _job_asset


def job_assets() -> List[AssetsDefinition]:
    return [build_job_asset(job) for job in JOBS]
