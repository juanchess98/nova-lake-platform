# Iceberg

## What it is in NovaLake

Apache Iceberg is the format of every table: Bronze, Silver, quarantine, Gold, and the model (`novalake.<layer>.<table>`). It gives ACID writes, snapshots, and schema evolution; its metadata lives in Nessie and its files in MinIO. Iceberg table properties also carry state that must publish with the data: the CDC offsets of Bronze and the watermark of Silver. Since Module 1 ([ADR-001](../decisions.md#adr-001-adopt-apache-iceberg-for-core-lakehouse-tables)).

## How to reach it

There is no Iceberg service. Tables are read and written through engines and the catalog:

- Spark (the only writer): `.\scripts\sql_shell.ps1 -Query "SELECT ..."`.
- DuckDB (read-only, any branch): `.\scripts\duck_query.ps1 -Query "SELECT ..." -Ref dev`.
- Metadata and branches: [Nessie](nessie.md); files: [MinIO](minio.md).

## Common tasks

- Inspect a table's snapshots: `.\scripts\sql_shell.ps1 -Query "SELECT * FROM novalake.silver.orders.snapshots"`.
- Read the CDC state of a table: the read tool `get_ingestion_status` shows the offsets and watermarks; the properties are `novalake.cdc.offsets`, `novalake.cdc.processed_through`, `novalake.cdc.loaded_at`, and `novalake.cdc.rebuilt_at`.
- See a table's history in an environment: the asset page in the console, or the read tool `get_table_history`.

## Good practices

- Write tables only from Spark jobs, through `job.publish`, so checks run before a table is visible ([`CLAUDE.md`](../../CLAUDE.md), conventions).
- CDC offsets and the Silver watermark are table properties on the run's branch; never store them in consumer groups or checkpoints, so they publish with the data ([ADR-019](../decisions.md#adr-019-change-data-capture-from-the-operational-postgres-debezium-kafka-incremental-merge)).
- Output schemas, table names, and the `novalake.bronze|silver|gold` namespaces change only with an ADR ([`CLAUDE.md`](../../CLAUDE.md), conventions).
- A schema change bumps the dataset's contract version: major for removed columns or changed types, minor for added columns ([ADR-021](../decisions.md#adr-021-an-operating-framework-for-changes-and-decisions)).

## Known problems

- **A Gold run fails `matches_contract_schema`.** The builder's output types differ from the `data_products` schema of the contract. Cast in the builder; the contract is the source.
- **Bronze rebuilt from the topic.** A Bronze load older than the tombstone retention (`NOVALAKE_CDC_DELETE_RETENTION_DAYS`, 30) rebuilds from the topic, and Silver then rebuilds in full. This is expected, not a failure.

## References

- [Module 1](../architecture/module_01_lakehouse_foundation.md), [Module 2 - Storage Evolution](../architecture/module_02_storage_evolution.md), [Module 8 - CDC Ingestion](../architecture/module_08_cdc_ingestion.md).
- [ADR-001](../decisions.md#adr-001-adopt-apache-iceberg-for-core-lakehouse-tables), [ADR-019](../decisions.md#adr-019-change-data-capture-from-the-operational-postgres-debezium-kafka-incremental-merge).
- Iceberg documentation: https://iceberg.apache.org/docs/latest/
