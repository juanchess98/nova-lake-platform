# PostgreSQL

## What it is in NovaLake

One PostgreSQL 16 holds the operational source and the platform's own state. The `ops` schema is the source of record of the six entities since Module 8: Debezium reads its changes through logical decoding (`wal_level=logical`). Other databases keep the state of Nessie, Dagster, Marquez, and Superset. Since Module 3.5 ([ADR-019](../decisions.md#adr-019-change-data-capture-from-the-operational-postgres-debezium-kafka-incremental-merge)).

## How to reach it

- Container `novalake-postgres`, port 5432 on the host, or `NOVALAKE_POSTGRES_HOST_PORT` from `.env`.
- Credentials: `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB` in `.env`.
- Schema of `ops`: `sql/postgres_init/001_init_ops_schema.sql`; the Nessie database: `sql/postgres_init/000_create_nessie_database.sql`.

## Common tasks

- Back up every database with the object store: `.\scripts\run_job.ps1 backup` (the job `novalake_backup` does it daily at 08:00 UTC, verifies it, and keeps seven). Check a backup without touching the platform: `verify-backup [-Backup <name>]`. List them: `list-backups` ([ADR-025](../decisions.md#adr-025-reliable-operations-health-by-the-contract-a-self-starting-platform-and-a-feed-that-survives-restores)).
- Simulate operational changes (captured by Debezium, loaded by the next run): `.\scripts\run_job.ps1 simulate`.
- Look at the replication slot and the retained WAL: the console's **Ingestion** page, or the read tool `get_ingestion_status`.

## Good practices

- A change to an entity's columns updates `metadata/datasets.yaml`, `sql/postgres_init/001_init_ops_schema.sql`, the raw generator, and the Silver job together ([`CLAUDE.md`](../../CLAUDE.md), conventions; checked by `tests/test_contracts.py`).
- Change `ops` data only through the simulator or the application it stands for, never by editing the raw CSV files ([`CLAUDE.md`](../../CLAUDE.md), boundaries).
- Ask before `run_job reset`: it deletes the Postgres volume, with the Nessie catalog and the services' state ([`CLAUDE.md`](../../CLAUDE.md), boundaries).

## Known problems

- **The backup is old.** The home page and the alerts say so after 48 hours. The daily job refuses while a pipeline run is active and fails when verification fails: read its run in Dagster (`novalake_backup`).
- **Host tools reach the wrong Postgres.** A native Postgres on the host holds port 5432, so host processes (the `novalake_ops` server) connect to it. Set `NOVALAKE_POSTGRES_HOST_PORT` (for example 55432) in `.env` and restart the stack.
- **WAL grows.** A paused or failed Debezium connector stops confirming the replication slot, so Postgres keeps WAL, up to 2 GB (`max_slot_wal_keep_size`). The check `replication_slot_wal_in_range` warns at half. Resume the connector (see [Kafka and Debezium](kafka-debezium.md)); while it runs, its heartbeat keeps the slot moving ([ADR-025](../decisions.md#adr-025-reliable-operations-health-by-the-contract-a-self-starting-platform-and-a-feed-that-survives-restores)).

## References

- [Module 3.5 - Agent-Ready Baseline](../architecture/module_03_5_agent_ready_baseline.md), [Module 8 - CDC Ingestion](../architecture/module_08_cdc_ingestion.md).
- [ADR-019](../decisions.md#adr-019-change-data-capture-from-the-operational-postgres-debezium-kafka-incremental-merge).
- PostgreSQL documentation: https://www.postgresql.org/docs/16/
