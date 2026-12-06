"""The pinned meaning of every Gold data product and dimensional model table (ADR-021, ADR-022):
metadata/definitions/<product>.yaml.

Each case runs the product's builder on fixed Silver inputs and compares every output row. A builder change that
alters a case fails here; changing the case itself needs a major version bump (scripts/check_contract.py).
"""

import importlib
from pathlib import Path
from typing import Any, Dict, List

import pytest
import yaml

pytest.importorskip("pyspark")  # core.pipeline -> core.quality imports pyspark

from core.contracts import DEFINITIONS_DIR, load_contract  # noqa: E402
from core.pipeline import JOBS, JobSpec  # noqa: E402

CONTRACT = load_contract()
GOLD_JOBS: Dict[str, JobSpec] = {job.writes[0].name: job for job in JOBS if job.writes[0].layer in ("gold", "model")}
DOCUMENTS = {path.stem: yaml.safe_load(path.read_text(encoding="utf-8")) for path in sorted(DEFINITIONS_DIR.glob("*.yaml"))}
CASES = [(product, name) for product, document in DOCUMENTS.items() for name in document["cases"]]


def test_every_data_product_and_model_table_pins_its_meaning():
    assert sorted(DOCUMENTS) == sorted([*CONTRACT.data_products, *CONTRACT.model])
    for product, document in DOCUMENTS.items():
        assert document["product"] == product, f"{product}.yaml names {document['product']}"
        assert document["cases"], f"{product} has no case"


@pytest.mark.parametrize("product,case", CASES, ids=[f"{p}-{c}" for p, c in CASES])
def test_cases_use_contract_columns_and_the_job_inputs(product, case):
    spec = DOCUMENTS[product]["cases"][case]
    reads = {reference.split(".")[1] for reference in GOLD_JOBS[product].reads}
    assert spec["description"].strip(), "a case says in words what it pins"
    assert set(spec["inputs"]) <= reads, f"inputs must be Silver tables the job reads: {sorted(reads)}"
    for entity, rows in spec["inputs"].items():
        columns = set(CONTRACT.entities[entity].schema)
        assert all(set(row) <= columns for row in rows), f"{entity} rows use columns outside the contract"
    product_columns = set(CONTRACT.dataset(product).schema)
    assert spec["expected"] and all(set(row) == product_columns for row in spec["expected"]), (
        "expected rows list every product column"
    )


def frame(spark, schema: Dict[str, str], rows: List[Dict[str, Any]]):
    """A DataFrame with the contract schema from rows written as text; missing columns are NULL."""
    from pyspark.sql import functions as F

    names = list(schema)
    text = spark.createDataFrame(
        [tuple(None if row.get(name) is None else str(row[name]) for name in names) for row in rows],
        ", ".join(f"{name} string" for name in names),
    )
    return text.select(*[F.col(name).cast(kind).alias(name) for name, kind in schema.items()])


def builder(product: str):
    module = importlib.import_module(Path(GOLD_JOBS[product].script).with_suffix("").as_posix().replace("/", "."))
    return getattr(module, f"build_{product}")


@pytest.mark.parametrize("product,case", CASES, ids=[f"{p}-{c}" for p, c in CASES])
def test_builder_keeps_its_pinned_meaning(spark, product, case):
    from pyspark.sql import functions as F

    spec = DOCUMENTS[product]["cases"][case]
    inputs = [
        frame(spark, CONTRACT.entities[entity].schema, spec["inputs"].get(entity, []))
        for entity in (reference.split(".")[1] for reference in GOLD_JOBS[product].reads)
    ]
    schema = CONTRACT.dataset(product).schema

    result = builder(product)(*inputs).select(*[F.col(name).cast(kind).alias(name) for name, kind in schema.items()])
    expected = frame(spark, schema, spec["expected"])

    rows = lambda df: sorted((tuple(row) for row in df.collect()), key=repr)  # noqa: E731
    assert rows(result) == rows(expected)
