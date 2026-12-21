# Kafka and Debezium

## What it is in NovaLake

Debezium, on Kafka Connect, captures every change of the `ops` schema in Postgres (connector `novalake-ops`, replication slot `novalake_cdc`) and writes one compacted Kafka topic per table (prefix `novalake`). Kafka runs in KRaft mode. Bronze jobs read the topics from the offsets stored in their table properties and merge the changes (`MERGE INTO`); Silver then processes only the changed keys. Since Module 8 ([ADR-019](../decisions.md#adr-019-change-data-capture-from-the-operational-postgres-debezium-kafka-incremental-merge)).

## How to reach it

- Kafka Connect REST API: http://localhost:8083 (`curl http://localhost:8083/connectors/novalake-ops/status`).
- The console's **Ingestion** page: connector and tasks, slot and retained WAL, topic and Bronze offsets, lag, and Silver watermarks.
- The read tool `get_ingestion_status`. Containers: `novalake-kafka`, `novalake-kafka-connect`, and `novalake-cdc-setup` (seeds `ops` and registers the connector).

## Common tasks

- Check the feed: the Ingestion page, or the connector status above.
- Resume a paused connector: the console's **Resume the CDC connector** action, or `curl -X PUT localhost:8083/connectors/novalake-ops/resume`.
- Produce changes for a demo: `.\scripts\run_job.ps1 simulate`, then run the pipeline.
- Load Bronze from the raw files instead of the feed: a run with the tag `novalake/source=csv`.

## Good practices

- Offsets and watermarks live only in table properties on the run's branch, never in consumer groups or checkpoints ([ADR-019](../decisions.md#adr-019-change-data-capture-from-the-operational-postgres-debezium-kafka-incremental-merge)).
- Each environment owns its offsets: a run never reads another environment's progress ([ADR-024](../decisions.md#adr-024-environments-feature-branches-and-actions-from-the-console)).
- Keep the connector's heartbeat: without it the slot advances only when an `ops` table changes, and Postgres keeps the WAL the other databases write meanwhile ([ADR-025](../decisions.md#adr-025-reliable-operations-health-by-the-contract-a-self-starting-platform-and-a-feed-that-survives-restores)).
- An evaluation that pauses the connector resumes it at the end; after an interrupted one, resume it yourself ([`CLAUDE.md`](../../CLAUDE.md), boundaries).

## Known problems

- **The connector is paused.** An evaluation was interrupted. Resume it (above); `cdc-setup` also resumes it when the stack starts.
- **Bronze rebuilt from the topic.** The last load was older than the tombstone retention (`NOVALAKE_CDC_DELETE_RETENTION_DAYS`, 30 days), so deletes could have been compacted away; Bronze rebuilds, and Silver rebuilds in full.
- **Bronze rebuilt with the reason `topic_recreated`.** The topic is not the one Bronze read: its Kafka id changed (after a restore, or a lost Kafka volume), or a stored offset is past its end. Rebuilding is what keeps Bronze from skipping events ([ADR-025](../decisions.md#adr-025-reliable-operations-health-by-the-contract-a-self-starting-platform-and-a-feed-that-survives-restores)).
- **The connector's task stays `UNASSIGNED` after Kafka returns.** Seen once after a Kafka outage with changes pending; restarting Kafka Connect (`docker restart novalake-kafka-connect`) brought it back without losing changes. The home page reports a stopped task.
- **The slot was dropped (`wal_status` lost).** Postgres keeps at most 2 GB of WAL for the slot; past it, after a long stop of the connector, the slot is dropped. Run `cdc-setup` (`run_job up`) so the connector takes a new snapshot; Bronze merges by key, so no row is duplicated.
- **Lag keeps growing.** No pipeline run has read the topics since the changes. Run the pipeline on the environment.

## References

- [Module 8 - CDC Ingestion](../architecture/module_08_cdc_ingestion.md).
- [ADR-019](../decisions.md#adr-019-change-data-capture-from-the-operational-postgres-debezium-kafka-incremental-merge).
- Debezium PostgreSQL connector: https://debezium.io/documentation/reference/stable/connectors/postgresql.html; Kafka: https://kafka.apache.org/documentation/
