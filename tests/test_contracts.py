"""Contract tests: raw files, the operational Postgres schema, and pipeline jobs must match datasets.yaml.

These tests need no Spark runtime, so they run everywhere (including Python 3.13 hosts).
"""

import csv
import re
from pathlib import Path
from typing import Dict, List, Tuple

import pytest
import yaml

PROJECT_ROOT = Path(__file__).resolve().parents[1]
CONTRACT_PATH = PROJECT_ROOT / "metadata" / "datasets.yaml"
OPS_SCHEMA_PATH = PROJECT_ROOT / "sql" / "postgres_init" / "001_init_ops_schema.sql"

CONTRACT_TO_POSTGRES_TYPE = {
    "string": "TEXT",
    "date": "DATE",
    "timestamp": "TIMESTAMP",
    "decimal(12,2)": "NUMERIC(12,2)",
    "int": "INTEGER",
    "boolean": "BOOLEAN",
}

CONTRACT = yaml.safe_load(CONTRACT_PATH.read_text(encoding="utf-8"))
ENTITIES: Dict[str, dict] = CONTRACT["entities"]


def parse_postgres_tables(sql: str) -> Dict[str, List[Tuple[str, str, bool]]]:
    """Return {table: [(column, type, nullable)]} for CREATE TABLE statements in the ops schema."""
    tables: Dict[str, List[Tuple[str, str, bool]]] = {}
    pattern = re.compile(r"CREATE TABLE IF NOT EXISTS ops\.(\w+)\s*\((.*?)\n\);", re.S)
    for name, body in pattern.findall(sql):
        columns = []
        for line in body.splitlines():
            line = line.strip().rstrip(",")
            if not line or line.split()[0].upper() in {"PRIMARY", "FOREIGN", "CONSTRAINT", "UNIQUE", "CHECK"}:
                continue
            parts = line.split()
            columns.append((parts[0], parts[1].upper(), "NOT NULL" not in line.upper()))
        tables[name] = columns
    return tables


POSTGRES_TABLES = parse_postgres_tables(OPS_SCHEMA_PATH.read_text(encoding="utf-8"))


@pytest.mark.parametrize("entity", sorted(ENTITIES))
def test_raw_csv_header_matches_contract(entity: str) -> None:
    spec = ENTITIES[entity]
    with (PROJECT_ROOT / spec["file_path"]).open(encoding="utf-8", newline="") as handle:
        header = next(csv.reader(handle))

    assert header == [column["name"] for column in spec["columns"]]


@pytest.mark.parametrize("entity", sorted(ENTITIES))
def test_postgres_ops_table_matches_contract(entity: str) -> None:
    assert entity in POSTGRES_TABLES, f"ops.{entity} is missing from {OPS_SCHEMA_PATH.name}"

    expected = [
        (column["name"], CONTRACT_TO_POSTGRES_TYPE[column["type"]], column["nullable"])
        for column in ENTITIES[entity]["columns"]
    ]
    assert POSTGRES_TABLES[entity] == expected


def test_postgres_has_no_tables_outside_contract() -> None:
    assert set(POSTGRES_TABLES) == set(ENTITIES)


@pytest.mark.parametrize("entity", sorted(ENTITIES))
def test_every_entity_has_bronze_and_silver_jobs(entity: str) -> None:
    assert (PROJECT_ROOT / "ingestion" / "batch" / f"load_{entity}_to_bronze.py").exists()
    assert (PROJECT_ROOT / "transformations" / "bronze_to_silver" / f"{entity}_silver.py").exists()


@pytest.mark.parametrize("entity", sorted(ENTITIES))
def test_contract_declares_primary_key_column(entity: str) -> None:
    spec = ENTITIES[entity]
    column_names = {column["name"] for column in spec["columns"]}
    assert spec["primary_key"] in column_names
    for foreign_key in spec.get("foreign_keys", []):
        local_column = foreign_key.split("->")[0].strip()
        assert local_column in column_names
