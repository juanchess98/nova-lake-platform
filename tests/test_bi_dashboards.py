"""BI (ADR-022, Module 10): Superset's reference dashboards read only Cube's views, and their metrics are only the
governed measures. Reads the exported bundle in bi/dashboards and the views in semantic/model/views (no Superset,
no Cube)."""

import json
import re
from pathlib import Path

import pytest
import yaml

from core import semantic

BUNDLE = Path("bi/dashboards")
MODEL = semantic.load_semantic_model()
VIEWS = semantic.load_views()
MEASURE = re.compile(r"^MEASURE\((\w+)\)$")
# Columns Cube's SQL API adds to every table; Superset lists them but they are not members of the view.
CUBE_SYSTEM_COLUMNS = {"__user", "__cubeJoinField"}


def load(kind: str):
    return [yaml.safe_load(path.read_text(encoding="utf-8")) for path in sorted((BUNDLE / kind).rglob("*.yaml"))]


DATABASES = load("databases")
DATASETS = load("datasets")
CHARTS = load("charts")
DASHBOARDS = load("dashboards")


def test_views_expose_existing_members_of_the_cubes_they_join():
    assert set(VIEWS) == {"sales", "product_sales", "payment_attempts", "shipment_operations"}
    for view in VIEWS.values():
        assert view.measures(MODEL), f"view {view.name} exposes no measure"


def test_a_view_must_follow_declared_joins_and_include_existing_members():
    good = {"name": "v", "cubes": [{"join_path": "orders.customers", "includes": ["country"]}]}
    assert semantic.parse_views([{"views": [good]}], MODEL)["v"].members == {"country": ("customers", "country")}
    bad_join = {"name": "v", "cubes": [{"join_path": "customers.orders", "includes": ["revenue"]}]}
    with pytest.raises(ValueError, match="no join"):
        semantic.parse_views([{"views": [bad_join]}], MODEL)
    bad_member = {"name": "v", "cubes": [{"join_path": "orders", "includes": ["profit"]}]}
    with pytest.raises(ValueError, match="no member"):
        semantic.parse_views([{"views": [bad_member]}], MODEL)
    twice = {"name": "v", "cubes": [
        {"join_path": "orders", "includes": ["order_count"]},
        {"join_path": "order_items", "includes": ["order_count"]},
    ]}
    with pytest.raises(ValueError, match="twice"):
        semantic.parse_views([{"views": [twice]}], MODEL)


def test_the_only_connection_is_cube_without_a_password():
    assert len(DATABASES) == 1
    database = DATABASES[0]
    assert database["database_name"] == "Cube"
    # Exports mask the password; the bootstrap fills it from .env at import.
    assert re.fullmatch(r"postgresql\+psycopg2://\w+:X+@cube:15432/db", database["sqlalchemy_uri"])
    assert not database["allow_dml"] and not database["allow_file_upload"]


def test_datasets_are_cube_views_never_custom_sql():
    database_uuid = DATABASES[0]["uuid"]
    assert sorted(dataset["table_name"] for dataset in DATASETS) == sorted(VIEWS)
    for dataset in DATASETS:
        assert dataset["database_uuid"] == database_uuid
        assert dataset["sql"] is None, f"{dataset['table_name']}: a dataset is a view, not custom SQL"
        view = VIEWS[dataset["table_name"]]
        columns = {column["column_name"] for column in dataset["columns"]}
        assert columns - CUBE_SYSTEM_COLUMNS <= set(view.members), dataset["table_name"]
        assert all(not column["expression"] for column in dataset["columns"]), "no calculated columns"


def test_dataset_metrics_are_only_certified_governed_measures():
    for dataset in DATASETS:
        view = VIEWS[dataset["table_name"]]
        assert dataset["metrics"], dataset["table_name"]
        for metric in dataset["metrics"]:
            match = MEASURE.match(metric["expression"])
            assert match, f"{dataset['table_name']}.{metric['metric_name']}: only MEASURE(<measure>), got {metric['expression']}"
            assert match.group(1) == metric["metric_name"]
            assert match.group(1) in view.measures(MODEL)
            certification = (metric["extra"] or {}).get("certification", {})
            assert certification.get("certified_by") == "team:novalake-platform", metric["metric_name"]


def test_charts_use_bundle_datasets_and_saved_metrics_only():
    datasets = {dataset["uuid"]: dataset for dataset in DATASETS}
    for chart in CHARTS:
        dataset = datasets[chart["dataset_uuid"]]
        metric_names = {metric["metric_name"] for metric in dataset["metrics"]}
        params = chart["params"]
        used = [params[key] for key in ("metric", "x_axis_sort") if isinstance(params.get(key), str)]
        used += [metric for metric in params.get("metrics", []) if isinstance(metric, str)]
        # Ad hoc metrics (dicts) would compute an aggregate outside the semantic layer.
        assert all(isinstance(metric, str) for metric in params.get("metrics", [])), chart["slice_name"]
        assert not isinstance(params.get("metric"), dict), chart["slice_name"]
        assert set(used) <= metric_names | {column["column_name"] for column in dataset["columns"]}, chart["slice_name"]


def test_three_reference_dashboards_with_their_charts_and_filters():
    assert sorted(dashboard["slug"] for dashboard in DASHBOARDS) == [
        "novalake-operations", "novalake-products", "novalake-sales"]
    charts = {chart["uuid"] for chart in CHARTS}
    datasets = {dataset["uuid"]: dataset for dataset in DATASETS}
    placed = set()
    for dashboard in DASHBOARDS:
        assert dashboard["published"]
        chart_uuids = {item["meta"]["uuid"] for item in dashboard["position"].values()
                       if isinstance(item, dict) and item.get("type") == "CHART"}
        assert chart_uuids and chart_uuids <= charts, dashboard["slug"]
        placed |= chart_uuids
        filters = dashboard["metadata"]["native_filter_configuration"]
        assert filters, dashboard["slug"]
        for native_filter in filters:
            for target in native_filter.get("targets", []):
                if "datasetUuid" in target:
                    columns = {column["column_name"] for column in datasets[target["datasetUuid"]]["columns"]}
                    assert target["column"]["name"] in columns
    assert placed == charts, "every chart in the bundle is on a dashboard"


def test_bundle_holds_no_instance_specific_files():
    # metadata.yaml (an export timestamp) is rebuilt at import; file names drop Superset's _<id> suffix.
    assert not (BUNDLE / "metadata.yaml").exists()
    assert not [path for path in BUNDLE.rglob("*.yaml") if re.search(r"_\d+\.yaml$", path.name)]
    assert json.dumps(DATABASES)  # parses as plain data
