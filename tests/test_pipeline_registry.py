"""The pipeline registry must describe what the job scripts actually do (no Spark needed)."""

import re

import pytest

from core.contracts import load_contract
from core.pipeline import ENTITIES, JOBS, table_spec, tables
from core.quality import ERROR

READ_PATTERN = re.compile(r'table_identifier\("(\w+)", "(\w+)"\)')
SILVER_WRITE_PATTERN = re.compile(r'publish_silver(?:_incremental)?\(\s*job,\s*"(\w+)"')
GOLD_WRITE_PATTERN = re.compile(r'job\.publish\("(\w+)", "(\w+)"')
BRONZE_WRITE_PATTERN = re.compile(r'ingest_raw_dataset_to_bronze\("(\w+)"\)')


def script_io(source: str):
    reads = {f"{layer}.{name}" for layer, name in READ_PATTERN.findall(source)}
    writes = {f"{layer}.{name}" for layer, name in GOLD_WRITE_PATTERN.findall(source)}
    for entity in SILVER_WRITE_PATTERN.findall(source):
        writes |= {f"silver.{entity}", f"quarantine.{entity}"}
    for entity in BRONZE_WRITE_PATTERN.findall(source):
        reads.add(f"raw.{entity}")
        writes.add(f"bronze.{entity}")
    return reads, writes


@pytest.mark.parametrize("job", JOBS, ids=lambda job: job.name)
def test_registry_matches_job_script(job):
    assert job.path.exists(), f"{job.script} is declared in core/pipeline.py but does not exist"

    reads, writes = script_io(job.path.read_text(encoding="utf-8"))

    assert reads == set(job.reads), f"{job.script} reads {sorted(reads)}, registry declares {sorted(job.reads)}"
    assert writes == {table.key for table in job.writes}


def test_every_read_is_a_raw_source_or_an_upstream_table():
    produced = set()
    for job in JOBS:  # JOBS is in execution order, so dependencies must already be produced
        for reference in job.dependencies:
            assert reference.startswith("raw.") or reference in produced, f"{job.name} reads {reference} too early"
        produced |= {table.key for table in job.writes}


def test_every_contract_entity_has_bronze_silver_and_quarantine_tables():
    assert set(load_contract().entities) == set(ENTITIES)
    keys = {table.key for table in tables()}
    for entity in ENTITIES:
        assert {f"bronze.{entity}", f"silver.{entity}", f"quarantine.{entity}"} <= keys


def test_table_names_are_unique():
    keys = [table.key for table in tables()]
    assert len(keys) == len(set(keys))


def test_silver_checks_use_the_contract_keys_and_schema():
    for entity, dataset in load_contract().entities.items():
        check_names = {check.name for check in table_spec("silver", entity).checks}
        assert f"unique_{'_'.join(dataset.key)}" in check_names
        assert {f"unique_{'_'.join(columns)}" for columns in dataset.unique_keys} <= check_names
        assert "matches_contract_schema" in check_names


def test_every_data_product_has_a_gold_job_with_its_grain_and_schema():
    gold_tables = {table.name for table in tables() if table.layer == "gold"}
    products = load_contract().data_products

    assert gold_tables == set(products)
    for name, product in products.items():
        check_names = {check.name for check in table_spec("gold", name).checks}
        assert {f"unique_{'_'.join(product.key)}", "matches_contract_schema"} <= check_names


def test_every_model_table_has_a_job_with_its_grain_schema_and_relationships():
    model = load_contract().model
    assert {table.name for table in tables() if table.layer == "model"} == set(model)
    for name, dataset in model.items():
        checks = {check.name: check for check in table_spec("model", name).checks}
        assert {f"unique_{'_'.join(dataset.key)}", "matches_contract_schema"} <= set(checks)
        for key in dataset.foreign_keys:
            check = checks[f"{key.column}_in_{key.entity}"]
            assert check.severity == ERROR and check.reads == (f"model.{key.entity}",), (name, key)


def test_model_jobs_build_from_the_silver_table_of_their_entity():
    for name, dataset in load_contract().model.items():
        job = next(job for job in JOBS if job.name == f"model_{name}")
        if dataset.built_from != "generated":
            assert f"silver.{dataset.built_from}" in job.reads, name


def test_tables_carry_contract_owner_freshness_and_version():
    for table in tables():
        assert table.owner.startswith("team:"), table.key
        assert table.freshness is not None and table.freshness.warn_after_hours < table.freshness.fail_after_hours
        assert table.contract_version, table.key


def test_silver_jobs_enforce_every_contract_foreign_key():
    # Reference rules need a join, so jobs write them; the contract says which ones must exist.
    for entity, dataset in load_contract().entities.items():
        script = next(job for job in JOBS if job.name == f"silver_{entity}").path.read_text(encoding="utf-8")
        for foreign_key in dataset.foreign_keys:
            assert f'QualityRule("{foreign_key.rule_name}"' in script, f"{entity}: {foreign_key.rule_name}"


def test_every_published_table_has_a_blocking_not_empty_check_except_quarantine():
    for table in tables():
        checks = {check.name: check for check in table.checks}
        if table.layer == "quarantine":
            assert all(check.severity != ERROR for check in table.checks), "quarantine checks must not block"
        else:
            assert checks["not_empty"].severity == ERROR


def test_top_products_blocks_a_ranking_across_currencies():
    # revenue_rank compares product_revenue without converting it: a second currency must stop the run.
    checks = {check.name: check for check in table_spec("gold", "top_products").checks}

    assert checks["single_currency"].severity == ERROR
    assert "currency" in load_contract().data_products["top_products"].schema


def test_check_names_are_unique_per_table():
    for table in tables():
        names = [check.name for check in table.checks]
        assert len(names) == len(set(names)), table.key
