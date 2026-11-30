"""The pipeline registry must describe what the job scripts actually do (no Spark needed)."""

import re

import pytest

from core.pipeline import ENTITIES, JOBS, load_contract, table_spec, tables
from core.quality import ERROR

READ_PATTERN = re.compile(r'table_identifier\("(\w+)", "(\w+)"\)')
SILVER_WRITE_PATTERN = re.compile(r'publish_silver\(job, "(\w+)"')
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
        for reference in job.reads:
            assert reference.startswith("raw.") or reference in produced, f"{job.name} reads {reference} too early"
        produced |= {table.key for table in job.writes}


def test_every_contract_entity_has_bronze_silver_and_quarantine_tables():
    assert set(load_contract()) == set(ENTITIES)
    keys = {table.key for table in tables()}
    for entity in ENTITIES:
        assert {f"bronze.{entity}", f"silver.{entity}", f"quarantine.{entity}"} <= keys


def test_table_names_are_unique():
    keys = [table.key for table in tables()]
    assert len(keys) == len(set(keys))


def test_silver_checks_use_the_contract_primary_key():
    for entity, spec in load_contract().items():
        check_names = {check.name for check in table_spec("silver", entity).checks}
        assert f"unique_{spec['primary_key']}" in check_names


def test_every_published_table_has_a_blocking_not_empty_check_except_quarantine():
    for table in tables():
        checks = {check.name: check for check in table.checks}
        if table.layer == "quarantine":
            assert all(check.severity != ERROR for check in table.checks), "quarantine checks must not block"
        else:
            assert checks["not_empty"].severity == ERROR


def test_check_names_are_unique_per_table():
    for table in tables():
        names = [check.name for check in table.checks]
        assert len(names) == len(set(names)), table.key
