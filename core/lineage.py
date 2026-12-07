"""OpenLineage events for NovaLake jobs (ADR-015), collected by Marquez.

Every Spark job sends START when it begins and COMPLETE (or FAIL) when it ends. The events say which
datasets the job read (from the pipeline registry) and wrote, with dataset facets:

- ``schema``: the columns and Spark types of the written table;
- ``version``: the Iceberg snapshot id, and the Nessie branch as a ``tags`` entry (``nessie_ref``);
- ``dataQualityAssertions``: the table checks and whether they passed;
- ``ownership`` and ``documentation``: from the data contract;
- ``outputStatistics`` (output facet): the row count.

Orchestrated jobs point to their Dagster run with a ``parent`` run facet, so Marquez groups the steps of
one pipeline run. The ``catalog/publish`` step reports which tables it merged into the environment's branch.
Each environment (ADR-024) reports in its own namespace (``novalake`` for production, ``novalake-dev``, ...),
set by Dagster in ``NOVALAKE_LINEAGE_NAMESPACE``.

Lineage is observability, not control: when ``NOVALAKE_LINEAGE_URL`` is empty, nothing is sent, and a
failure to send is logged and never fails a job.
"""

import logging
import os
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Iterable, List, Optional, Sequence, Tuple

from openlineage.client import OpenLineageClient
from openlineage.client.event_v2 import InputDataset, Job, OutputDataset, Run, RunEvent, RunState
from openlineage.client.facet_v2 import (
    data_quality_assertions_dataset,
    dataset_version_dataset,
    documentation_dataset,
    documentation_job,
    error_message_run,
    job_type_job,
    output_statistics_output_dataset,
    ownership_dataset,
    ownership_job,
    parent_run,
    schema_dataset,
    tags_dataset,
    tags_run,
)
from openlineage.client.transport.http import HttpConfig, HttpTransport

from core.contracts import load_contract
from core.quality import CheckResult

LINEAGE_URL_ENV_VAR = "NOVALAKE_LINEAGE_URL"
NAMESPACE_ENV_VAR = "NOVALAKE_LINEAGE_NAMESPACE"
DEFAULT_NAMESPACE = "novalake"
NAMESPACE = os.getenv(NAMESPACE_ENV_VAR, DEFAULT_NAMESPACE)
RAW_NAMESPACE = "file"
PRODUCER = "urn:novalake:core.lineage"
PARENT_RUN_ENV_VAR = "NOVALAKE_PARENT_RUN_ID"
PARENT_JOB_ENV_VAR = "NOVALAKE_PARENT_JOB"
PARENT_NAMESPACE = "dagster"

logger = logging.getLogger("novalake.lineage")


@dataclass
class PublishedTable:
    """What a job wrote, as ``JobRun.publish`` records it."""

    layer: str
    table: str
    schema: List[Tuple[str, str]]
    row_count: int
    snapshot_id: Optional[str]
    catalog_ref: str
    checks: List[CheckResult] = field(default_factory=list)


def dataset_name(reference: str) -> Tuple[str, str]:
    """(namespace, name) for a registry reference: ``silver.orders`` or ``raw.orders`` (the source CSV)."""
    layer, table = reference.split(".")
    if layer == "raw":
        return RAW_NAMESPACE, load_contract().entities[table].file_path or f"data/raw/{table}.csv"
    return NAMESPACE, reference


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _parent_facets(parent_run_id: Optional[str], parent_job: Optional[str]) -> dict:
    if not parent_run_id or not parent_job:
        return {}
    return {
        "parent": parent_run.ParentRunFacet(
            run=parent_run.Run(runId=parent_run_id),
            job=parent_run.Job(namespace=PARENT_NAMESPACE, name=parent_job),
        )
    }


def _job(name: str, description: str, namespace: Optional[str] = None) -> Job:
    return Job(
        namespace=namespace or NAMESPACE,
        name=name,
        facets={
            "jobType": job_type_job.JobTypeJobFacet(processingType="BATCH", integration="NOVALAKE", jobType="JOB"),
            "documentation": documentation_job.DocumentationJobFacet(description=description),
            "ownership": ownership_job.OwnershipJobFacet(
                owners=[ownership_job.Owner(name=_default_owner(), type="TEAM")]
            ),
        },
    )


def _default_owner() -> str:
    entities = load_contract().entities
    return next(iter(entities.values())).owner if entities else "team:novalake-platform"


def _contract_dataset(table: str):
    try:
        return load_contract().dataset(table)
    except KeyError:
        return None


def _input(reference: str) -> InputDataset:
    namespace, name = dataset_name(reference)
    return InputDataset(namespace=namespace, name=name)


def _output(published: PublishedTable) -> OutputDataset:
    contract = _contract_dataset(published.table)
    facets: dict = {
        "schema": schema_dataset.SchemaDatasetFacet(
            fields=[schema_dataset.SchemaDatasetFacetFields(name=name, type=kind) for name, kind in published.schema]
        ),
        "dataQualityAssertions": data_quality_assertions_dataset.DataQualityAssertionsDatasetFacet(
            assertions=[
                data_quality_assertions_dataset.Assertion(
                    assertion=check.name, success=check.passed, severity=check.severity
                )
                for check in published.checks
            ]
        ),
        "tags": tags_dataset.TagsDatasetFacet(
            tags=[tags_dataset.TagsDatasetFacetFields(key="nessie_ref", value=published.catalog_ref, source="NESSIE")]
        ),
    }
    if published.snapshot_id:
        facets["version"] = dataset_version_dataset.DatasetVersionDatasetFacet(datasetVersion=published.snapshot_id)
    if contract is not None:
        facets["documentation"] = documentation_dataset.DocumentationDatasetFacet(description=contract.description)
        facets["ownership"] = ownership_dataset.OwnershipDatasetFacet(
            owners=[ownership_dataset.Owner(name=contract.owner, type="TEAM")]
        )
    return OutputDataset(
        namespace=NAMESPACE,
        name=f"{published.layer}.{published.table}",
        facets=facets,
        outputFacets={
            "outputStatistics": output_statistics_output_dataset.OutputStatisticsOutputDatasetFacet(
                rowCount=published.row_count
            )
        },
    )


def start_event(
    job_name: str,
    description: str,
    run_id: str,
    reads: Sequence[str],
    parent_run_id: Optional[str] = None,
    parent_job: Optional[str] = None,
) -> RunEvent:
    return RunEvent(
        eventType=RunState.START,
        eventTime=_now(),
        producer=PRODUCER,
        run=Run(runId=run_id, facets=_parent_facets(parent_run_id, parent_job)),
        job=_job(job_name, description),
        inputs=[_input(reference) for reference in reads],
    )


def end_event(
    job_name: str,
    description: str,
    run_id: str,
    reads: Sequence[str],
    outputs: Iterable[PublishedTable],
    error: Optional[BaseException] = None,
    parent_run_id: Optional[str] = None,
    parent_job: Optional[str] = None,
) -> RunEvent:
    run_facets = _parent_facets(parent_run_id, parent_job)
    if error is not None:
        run_facets["errorMessage"] = error_message_run.ErrorMessageRunFacet(
            message=str(error)[:2000], programmingLanguage="python"
        )
    return RunEvent(
        eventType=RunState.FAIL if error is not None else RunState.COMPLETE,
        eventTime=_now(),
        producer=PRODUCER,
        run=Run(runId=run_id, facets=run_facets),
        job=_job(job_name, description),
        inputs=[_input(reference) for reference in reads],
        outputs=[_output(published) for published in outputs],
    )


def publish_event(
    run_id: str,
    branch: str,
    main_hash: str,
    tables: Sequence[str],
    parent_run_id: Optional[str] = None,
    parent_job: Optional[str] = None,
    target: str = "main",
    namespace: Optional[str] = None,
) -> RunEvent:
    """The write-audit-publish merge: the run's tables became visible on the environment's branch (``target``),
    reported in the environment's lineage namespace."""
    namespace = namespace or NAMESPACE
    run_facets = _parent_facets(parent_run_id, parent_job)
    run_facets["nessie"] = tags_run.TagsRunFacet(
        tags=[
            tags_run.TagsRunFacetFields(key="branch", value=branch, source="NESSIE"),
            tags_run.TagsRunFacetFields(key="target", value=target, source="NESSIE"),
            tags_run.TagsRunFacetFields(key="main_hash", value=main_hash, source="NESSIE"),
        ]
    )
    return RunEvent(
        eventType=RunState.COMPLETE,
        eventTime=_now(),
        producer=PRODUCER,
        run=Run(runId=run_id, facets=run_facets),
        job=_job(
            "publish_main",
            "Merge the run's Nessie branch into the environment's branch after every blocking check passed.",
            namespace,
        ),
        inputs=[InputDataset(namespace=namespace, name=table) for table in tables],
    )


def new_run_id() -> str:
    return str(uuid.uuid4())


class LineageEmitter:
    """Sends events to Marquez. Disabled without a URL; send failures are logged, never raised."""

    def __init__(self, url: Optional[str] = None, client: Optional[Any] = None) -> None:
        self.url = os.getenv(LINEAGE_URL_ENV_VAR, "") if url is None else url
        self._client = client
        if self._client is None and self.url:
            # One quick retry: lineage must not slow a job down when Marquez is not running.
            config = HttpConfig(url=self.url, timeout=5.0, retry={"total": 1, "backoff_factor": 0.2})
            self._client = OpenLineageClient(transport=HttpTransport(config))
        self._warned = False

    @property
    def enabled(self) -> bool:
        return self._client is not None

    def emit(self, event: RunEvent) -> bool:
        if self._client is None:
            return False
        try:
            self._client.emit(event)
            return True
        except Exception as error:  # noqa: BLE001 - lineage never fails a job
            if not self._warned:
                logger.warning("Could not send lineage to %s: %s", self.url, error)
                self._warned = True
            return False
