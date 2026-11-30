"""NovaLake pipeline registry: which job writes which tables, what it reads, and how each table is checked.

This module is the single description of the pipeline graph. The Dagster definitions in
``orchestration/`` are generated from it, jobs look up their table checks here, and
``tests/test_pipeline_registry.py`` verifies that every job reads exactly the tables declared.

It has no Dagster dependency, so CLI runs, tests, and agents can read it directly.
"""

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Dict, List, Tuple

import yaml

from core import quality
from core.config import PROJECT_ROOT, QUARANTINE_NAMESPACE

CONTRACT_PATH = PROJECT_ROOT / "metadata" / "datasets.yaml"

ENTITIES = ("customers", "products", "orders", "order_items", "payments", "shipments")


@dataclass(frozen=True)
class TableSpec:
    layer: str
    name: str
    description: str
    checks: Tuple[quality.DataCheck, ...]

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


@lru_cache(maxsize=1)
def load_contract() -> Dict:
    with CONTRACT_PATH.open(encoding="utf-8") as handle:
        return yaml.safe_load(handle)["entities"]


def _bronze(entity: str) -> TableSpec:
    columns = [column["name"] for column in load_contract()[entity]["columns"]]
    return TableSpec(
        "bronze",
        entity,
        f"Raw {entity} as loaded from data/raw/{entity}.csv, plus ingestion metadata.",
        (quality.not_empty(), quality.has_columns(columns)),
    )


def _silver(entity: str, *extra_checks: quality.DataCheck) -> TableSpec:
    primary_key = load_contract()[entity]["primary_key"]
    return TableSpec(
        "silver",
        entity,
        f"Validated, standardized, deduplicated {entity}.",
        (quality.not_empty(), quality.unique(primary_key), *extra_checks),
    )


def _quarantine(entity: str) -> TableSpec:
    return TableSpec(
        QUARANTINE_NAMESPACE,
        entity,
        f"{entity} records rejected by Silver quality rules, with _rejection_reasons and _raw_record.",
        (
            quality.is_empty(
                "no_rejected_rows",
                "No records were rejected. Inspect _rejection_reasons when this warns.",
            ),
        ),
    )


def _gold(name: str, description: str, grain: Tuple[str, ...], *row_checks: quality.DataCheck) -> TableSpec:
    return TableSpec("gold", name, description, (quality.not_empty(), quality.unique(*grain), *row_checks))


def _bronze_job(entity: str) -> JobSpec:
    return JobSpec(
        f"bronze_{entity}",
        f"ingestion/batch/load_{entity}_to_bronze.py",
        (_bronze(entity),),
        (f"raw.{entity}",),
    )


def _silver_job(entity: str, reads: Tuple[str, ...], *extra_checks: quality.DataCheck) -> JobSpec:
    return JobSpec(
        f"silver_{entity}",
        f"transformations/bronze_to_silver/{entity}_silver.py",
        (_silver(entity, *extra_checks), _quarantine(entity)),
        (f"bronze.{entity}", *reads),
    )


def _gold_job(table: TableSpec, reads: Tuple[str, ...]) -> JobSpec:
    return JobSpec(f"gold_{table.name}", f"transformations/silver_to_gold/{table.name}.py", (table,), reads)


def _build_jobs() -> Tuple[JobSpec, ...]:
    bronze_jobs = tuple(_bronze_job(entity) for entity in ENTITIES)
    silver_jobs = (
        _silver_job("customers", (), quality.unique("email")),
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
                "Completed-order revenue per day and currency.",
                ("order_date", "currency"),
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
                "Completed-order revenue per day, customer country, and currency.",
                ("order_date", "country", "currency"),
                quality.rows_satisfy(
                    "non_negative_revenue", "gross_revenue is >= 0.", quality.at_least("gross_revenue", 0)
                ),
            ),
            ("silver.orders", "silver.customers"),
        ),
        _gold_job(
            _gold(
                "top_products",
                "Top products by completed-order revenue.",
                ("product_id", "currency"),
                quality.rows_satisfy("units_sold_positive", "units_sold is >= 1.", quality.at_least("units_sold", 1)),
            ),
            ("silver.order_items", "silver.orders", "silver.products"),
        ),
        _gold_job(
            _gold(
                "customer_revenue",
                "Lifetime completed-order revenue per customer and currency.",
                ("customer_id", "currency"),
                quality.rows_satisfy(
                    "non_negative_revenue", "lifetime_revenue is >= 0.", quality.at_least("lifetime_revenue", 0)
                ),
            ),
            ("silver.orders", "silver.customers"),
        ),
        _gold_job(
            _gold(
                "payment_success_rate",
                "Payment attempts and success rate per day, method, and currency.",
                ("payment_date", "payment_method", "currency"),
                quality.rows_satisfy(
                    "success_rate_in_range", "success_rate is between 0 and 1.", quality.between("success_rate", 0, 1)
                ),
            ),
            ("silver.payments",),
        ),
        _gold_job(
            _gold(
                "shipment_delivery_summary",
                "Shipment counts, delivery rate, and delivery time per day, country, and carrier.",
                ("shipment_date", "shipping_country", "carrier"),
                quality.rows_satisfy(
                    "delivery_rate_in_range",
                    "delivery_rate is between 0 and 1.",
                    quality.between("delivery_rate", 0, 1),
                ),
            ),
            ("silver.shipments",),
        ),
    )
    return bronze_jobs + silver_jobs + gold_jobs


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
