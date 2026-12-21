"""NovaLake pipeline registry: which job writes which tables, what it reads, and how each table is checked.

This module is the single description of the pipeline graph. The Dagster definitions in
``orchestration/`` are generated from it, jobs look up their table checks here, and
``tests/test_pipeline_registry.py`` verifies that every job reads exactly the tables declared.

It has no Dagster dependency, so CLI runs, tests, and agents can read it directly.

Module 6 (ADR-014): table descriptions, keys, schemas, owners, and freshness come from the data contract
(``core/contracts.py``). Only the graph (which script reads what) and the Gold KPI checks are declared here.

Module 10 (ADR-022): the dimensional model (``novalake.model``) is built from Silver beside Gold. Its tables
get the same blocking checks as Gold plus one ``<column>_in_<table>`` check per contract relationship.
"""

from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional, Tuple

from core import quality
from core.config import MODEL_NAMESPACE, PROJECT_ROOT, QUARANTINE_NAMESPACE
from core.contracts import Dataset, Freshness, load_contract

ENTITIES: Tuple[str, ...] = tuple(load_contract().entities)


@dataclass(frozen=True)
class TableSpec:
    layer: str
    name: str
    description: str
    checks: Tuple[quality.DataCheck, ...]
    owner: str = ""
    freshness: Optional[Freshness] = None
    contract_version: str = ""

    @property
    def key(self) -> str:
        return f"{self.layer}.{self.name}"


@dataclass(frozen=True)
class JobSpec:
    name: str
    script: str
    writes: Tuple[TableSpec, ...]
    reads: Tuple[str, ...]

    @property
    def path(self) -> Path:
        return PROJECT_ROOT / self.script

    @property
    def dependencies(self) -> Tuple[str, ...]:
        """Tables that must exist before the job runs: what it reads, plus what its checks read."""
        checked = (reference for table in self.writes for check in table.checks for reference in check.reads)
        return tuple(dict.fromkeys((*self.reads, *checked)))


def _table(layer: str, dataset: Dataset, description: str, checks: Tuple[quality.DataCheck, ...]) -> TableSpec:
    return TableSpec(layer, dataset.name, description, checks, dataset.owner, dataset.freshness, dataset.version)


def _bronze(entity: str) -> TableSpec:
    dataset = load_contract().entities[entity]
    return _table(
        "bronze",
        dataset,
        (
            f"Raw {entity} (all columns as strings) with ingestion metadata: the current state of Postgres "
            f"ops.{entity} merged from its Debezium change feed (CDC, the scheduled pipeline), or {dataset.file_path} "
            "(CSV, fault-injection runs)."
        ),
        (
            quality.not_empty(),
            quality.has_columns(dataset.column_names),
            quality.no_unexpected_columns(dataset.column_names),
            quality.cdc_connector_running(),
            quality.replication_slot_wal_in_range(),
        ),
    )


def _silver(entity: str) -> TableSpec:
    dataset = load_contract().entities[entity]
    return _table(
        "silver",
        dataset,
        f"{dataset.description} Validated, standardized, and deduplicated.",
        (
            quality.not_empty(),
            quality.unique(*dataset.key),
            *(quality.unique(*columns) for columns in dataset.unique_keys),
            quality.matches_schema(dataset.schema),
        ),
    )


def _quarantine(entity: str) -> TableSpec:
    return _table(
        QUARANTINE_NAMESPACE,
        load_contract().entities[entity],
        f"{entity} records rejected by Silver quality rules, with _rejection_reasons and _raw_record.",
        (
            quality.is_empty(
                "no_rejected_rows",
                "No records were rejected. Inspect _rejection_reasons when this warns.",
            ),
        ),
    )


def _gold(name: str, *row_checks: quality.DataCheck) -> TableSpec:
    dataset = load_contract().data_products[name]
    return _table(
        "gold",
        dataset,
        dataset.description,
        (quality.not_empty(), quality.unique(*dataset.key), quality.matches_schema(dataset.schema), *row_checks),
    )


def _model(name: str, *row_checks: quality.DataCheck) -> TableSpec:
    dataset = load_contract().model[name]
    relationships = tuple(
        quality.references(key.column, f"{MODEL_NAMESPACE}.{key.entity}", key.ref_column) for key in dataset.foreign_keys
    )
    return _table(
        MODEL_NAMESPACE,
        dataset,
        dataset.description,
        (
            quality.not_empty(),
            quality.unique(*dataset.key),
            quality.matches_schema(dataset.schema),
            *relationships,
            *row_checks,
        ),
    )


def _model_job(name: str, reads: Tuple[str, ...]) -> JobSpec:
    return JobSpec(f"model_{name}", f"transformations/silver_to_model/{name}.py", (_model(name),), reads)


def _bronze_job(entity: str) -> JobSpec:
    return JobSpec(
        f"bronze_{entity}",
        f"ingestion/batch/load_{entity}_to_bronze.py",
        (_bronze(entity),),
        (f"raw.{entity}",),
    )


def _silver_job(entity: str, reads: Tuple[str, ...]) -> JobSpec:
    return JobSpec(
        f"silver_{entity}",
        f"transformations/bronze_to_silver/{entity}_silver.py",
        (_silver(entity), _quarantine(entity)),
        (f"bronze.{entity}", *reads),
    )


def _gold_job(table: TableSpec, reads: Tuple[str, ...]) -> JobSpec:
    return JobSpec(f"gold_{table.name}", f"transformations/silver_to_gold/{table.name}.py", (table,), reads)


def _build_jobs() -> Tuple[JobSpec, ...]:
    bronze_jobs = tuple(_bronze_job(entity) for entity in ENTITIES)
    silver_jobs = (
        _silver_job("customers", ()),
        _silver_job("products", ()),
        _silver_job("orders", ("silver.customers",)),
        _silver_job("order_items", ("silver.orders", "silver.products")),
        _silver_job("payments", ("silver.orders",)),
        _silver_job("shipments", ("silver.orders",)),
    )
    gold_jobs = (
        _gold_job(
            _gold(
                "daily_revenue",
                quality.rows_satisfy(
                    "non_negative_revenue", "daily_revenue is >= 0.", quality.at_least("daily_revenue", 0)
                ),
                quality.rows_satisfy("has_orders", "order_count is >= 1.", quality.at_least("order_count", 1)),
            ),
            ("silver.orders",),
        ),
        _gold_job(
            _gold(
                "sales_by_country",
                quality.rows_satisfy(
                    "non_negative_revenue", "gross_revenue is >= 0.", quality.at_least("gross_revenue", 0)
                ),
            ),
            ("silver.orders", "silver.customers"),
        ),
        _gold_job(
            _gold(
                "top_products",
                quality.rows_satisfy("units_sold_positive", "units_sold is >= 1.", quality.at_least("units_sold", 1)),
                # The rank orders product_revenue across all rows, so it is only meaningful in one currency.
                quality.single_value(
                    "currency", "Every row has the same currency: revenue_rank compares amounts without converting them."
                ),
            ),
            ("silver.order_items", "silver.orders", "silver.products"),
        ),
        _gold_job(
            _gold(
                "customer_revenue",
                quality.rows_satisfy(
                    "non_negative_revenue", "lifetime_revenue is >= 0.", quality.at_least("lifetime_revenue", 0)
                ),
            ),
            ("silver.orders", "silver.customers"),
        ),
        _gold_job(
            _gold(
                "payment_success_rate",
                quality.rows_satisfy(
                    "success_rate_in_range", "success_rate is between 0 and 1.", quality.between("success_rate", 0, 1)
                ),
            ),
            ("silver.payments",),
        ),
        _gold_job(
            _gold(
                "shipment_delivery_summary",
                quality.rows_satisfy(
                    "delivery_rate_in_range",
                    "delivery_rate is between 0 and 1.",
                    quality.between("delivery_rate", 0, 1),
                ),
            ),
            ("silver.shipments",),
        ),
    )
    model_jobs = (  # dimensions first: the facts' relationship checks read them
        _model_job("dim_customer", ("silver.customers",)),
        _model_job("dim_product", ("silver.products",)),
        _model_job("dim_date", ("silver.orders", "silver.payments", "silver.shipments")),
        _model_job("fct_orders", ("silver.orders",)),
        _model_job("fct_order_items", ("silver.order_items", "silver.orders")),
        _model_job("fct_payments", ("silver.payments",)),
        _model_job("fct_shipments", ("silver.shipments",)),
    )
    return bronze_jobs + silver_jobs + gold_jobs + model_jobs


JOBS: Tuple[JobSpec, ...] = _build_jobs()


def tables() -> List[TableSpec]:
    return [table for job in JOBS for table in job.writes]


def table_spec(layer: str, name: str) -> TableSpec:
    for table in tables():
        if table.layer == layer and table.name == name:
            return table
    raise KeyError(f"Table {layer}.{name} is not declared in core/pipeline.py")


def job_for_script(script: str) -> JobSpec:
    for job in JOBS:
        if job.script == script:
            return job
    raise KeyError(f"Script {script} is not declared in core/pipeline.py")
