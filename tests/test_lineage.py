"""OpenLineage events: what NovaLake jobs tell Marquez (no Spark, no network)."""

import json

from openlineage.client.serde import Serde

from core import lineage
from core.quality import ERROR, WARN, CheckResult

RUN_ID = "0b4c9a5e-6f1d-4c55-9a43-0d3f1f0c9b11"
DAGSTER_RUN = "1a2b3c4d-0000-1111-2222-333344445555"


def as_json(event):
    return json.loads(Serde.to_json(event))


def published_orders():
    return lineage.PublishedTable(
        layer="silver",
        table="orders",
        schema=[("order_id", "string"), ("total_amount", "decimal(12,2)")],
        row_count=15000,
        snapshot_id="42",
        catalog_ref="run-1a2b3c4d",
        checks=[CheckResult("not_empty", True, ERROR), CheckResult("no_rejected_rows", False, WARN)],
    )


def test_start_event_names_the_job_inputs_and_parent_run():
    event = as_json(
        lineage.start_event(
            "silver_orders", "orders", RUN_ID, ["bronze.orders", "silver.customers"], DAGSTER_RUN, "novalake_pipeline"
        )
    )

    assert event["eventType"] == "START"
    assert (event["job"]["namespace"], event["job"]["name"]) == ("novalake", "silver_orders")
    assert [(d["namespace"], d["name"]) for d in event["inputs"]] == [
        ("novalake", "bronze.orders"),
        ("novalake", "silver.customers"),
    ]
    parent = event["run"]["facets"]["parent"]
    assert parent["run"]["runId"] == DAGSTER_RUN
    assert (parent["job"]["namespace"], parent["job"]["name"]) == ("dagster", "novalake_pipeline")


def test_raw_inputs_are_the_contract_source_files():
    event = as_json(lineage.start_event("bronze_orders", "orders", RUN_ID, ["raw.orders"]))

    assert event["inputs"] == [{"namespace": "file", "name": "data/raw/orders.csv", "facets": {}, "inputFacets": {}}]
    assert "parent" not in event["run"]["facets"]


def test_complete_event_describes_the_written_table():
    event = as_json(lineage.end_event("silver_orders", "orders", RUN_ID, ["bronze.orders"], [published_orders()]))
    (output,) = event["outputs"]

    assert event["eventType"] == "COMPLETE"
    assert output["name"] == "silver.orders"
    assert output["outputFacets"]["outputStatistics"]["rowCount"] == 15000
    assert output["facets"]["version"]["datasetVersion"] == "42"
    assert [f["name"] for f in output["facets"]["schema"]["fields"]] == ["order_id", "total_amount"]
    assert [(a["assertion"], a["success"]) for a in output["facets"]["dataQualityAssertions"]["assertions"]] == [
        ("not_empty", True),
        ("no_rejected_rows", False),
    ]
    assert output["facets"]["tags"]["tags"][0] == {"key": "nessie_ref", "value": "run-1a2b3c4d", "source": "NESSIE"}
    assert output["facets"]["ownership"]["owners"][0]["name"] == "team:novalake-platform"


def test_failed_job_sends_fail_with_the_error():
    event = as_json(lineage.end_event("gold_daily_revenue", "x", RUN_ID, [], [], error=RuntimeError("boom")))

    assert event["eventType"] == "FAIL"
    assert event["run"]["facets"]["errorMessage"]["message"] == "boom"


def test_publish_event_records_the_merge():
    event = as_json(lineage.publish_event(RUN_ID, "run-1a2b3c4d", "abc123", ["gold.daily_revenue"], DAGSTER_RUN, "p"))

    assert event["job"]["name"] == "publish_main"
    assert [d["name"] for d in event["inputs"]] == ["gold.daily_revenue"]
    tags = {tag["key"]: tag["value"] for tag in event["run"]["facets"]["nessie"]["tags"]}
    assert tags == {"branch": "run-1a2b3c4d", "target": "main", "main_hash": "abc123"}
    assert event["job"]["namespace"] == "novalake"


def test_publish_event_reports_in_the_environment_namespace():
    event = as_json(
        lineage.publish_event(RUN_ID, "run-1a2b3c4d", "abc", ["gold.x"], target="dev", namespace="novalake-dev")
    )

    assert event["job"]["namespace"] == "novalake-dev"
    assert event["inputs"][0]["namespace"] == "novalake-dev"
    assert {t["key"]: t["value"] for t in event["run"]["facets"]["nessie"]["tags"]}["target"] == "dev"


def test_emitter_is_disabled_without_a_url():
    emitter = lineage.LineageEmitter(url="")

    assert not emitter.enabled
    assert emitter.emit(lineage.start_event("x", "x", RUN_ID, [])) is False


class BrokenClient:
    def __init__(self):
        self.calls = 0

    def emit(self, event):
        self.calls += 1
        raise ConnectionError("marquez is down")


def test_emitter_never_fails_a_job():
    client = BrokenClient()
    emitter = lineage.LineageEmitter(url="http://marquez:5000", client=client)

    assert emitter.emit(lineage.start_event("x", "x", RUN_ID, [])) is False
    assert emitter.emit(lineage.start_event("x", "x", RUN_ID, [])) is False
    assert client.calls == 2
