# Module 8 - CDC Ingestion

Module 8 makes the operational Postgres the source of record and loads its changes incrementally: Debezium captures the write-ahead log of the `ops` schema into Kafka, Bronze jobs `MERGE` only the new events, and Silver recomputes only the keys that changed. Ingestion health (connector state, offsets, lag) is visible in Dagster and to agents through the MCP server. Silver and Gold tables, names, and schemas are unchanged. Rationale: ADR-019 in `docs/decisions.md`.

## What Changed

| Area | Module 7 | Module 8 |
| --- | --- | --- |
| Source of record | six CSV snapshots in `data/raw` | Postgres `ops` (seeded from the same files); CSV stays for evaluations and CLI runs |
| Capture | none | Debezium 3.7.1 on Kafka Connect, `pgoutput`, publication and slot `novalake_cdc` |
| Transport | none | Kafka 4.3.2 (KRaft), one compacted topic per table: `novalake.ops.<entity>` |
| Bronze | full reload of each file | `MERGE INTO` of the events since the stored offsets; deletes kept as marked rows |
| Silver | full rebuild | recompute only the keys whose rows or parent rows changed since the watermark |
| Offsets | n/a | Bronze table property on the run's Nessie branch: moves to `main` only when the run publishes |
| Checks | 68 | plus `cdc_connector_running` (WARN) on each Bronze table: 74 |
| MCP tools | eleven | twelve: `get_ingestion_status` |
| Evaluations | six file faults | plus two feed faults: `cdc_connector_paused`, `cdc_new_column_products` |

## Components

```mermaid
flowchart LR
    sim["change simulator<br/>run_job simulate"] --> ops["Postgres ops<br/>wal_level=logical"]
    setup["cdc-setup<br/>seed + register connector"] --> ops
    setup --> connect
    ops -- "WAL, slot novalake_cdc" --> connect["Kafka Connect<br/>Debezium connector novalake-ops"]
    connect --> kafka["Kafka (KRaft)<br/>novalake.ops.* compacted"]
    kafka -- "batch read, offsets from the branch" --> bronze["Bronze CDC jobs<br/>MERGE INTO"]
    bronze --> silver["Silver jobs<br/>changed keys only"]
    silver --> gold["Gold jobs<br/>full rebuild"]
    dagster["Dagster"] -. "runs, checks, metadata" .- bronze
    mcp["MCP get_ingestion_status"] -. "connector, slot, offsets, watermarks" .- kafka
```

### Capture: Postgres to Kafka

- Postgres runs with `wal_level=logical`. `cdc-setup` (a one-shot service on the Dagster image) creates the `ops` schema if it is missing, seeds it from `data/raw` when it is empty (parents first), and registers the connector through the Kafka Connect REST API. Every step is idempotent, and it resumes a connector an interrupted evaluation left paused.
- The connector uses `pgoutput` with a filtered publication, so it captures only the six contract tables and needs no server plugin.
- Events are JSON without schemas. Decimals are strings, so `NUMERIC(12,2)` keeps its exact value. Timestamps are microseconds since the epoch, and dates are days. A delete is followed by a tombstone.
- Topics are compacted: Kafka keeps the latest event of every key forever, so Bronze can always be rebuilt from the topic.

### Bronze: incremental MERGE

`ingestion/cdc/bronze.py`, called by the six Bronze jobs when the source is `cdc`:

1. Read the offsets this table consumed last: the table property `novalake.cdc.offsets` on the run's branch.
2. Read the topic from those offsets to the current end offsets (Spark's Kafka batch source). With no stored offsets, or offsets past the end (the topic was recreated), rebuild from the earliest offset.
3. Turn each event into a Bronze row. Values become the same text as in the CSV files, so Silver parses both sources the same way. Tombstones are skipped. Five columns are added: `_cdc_op` (`r` snapshot, `c`, `u`, `d`), `_cdc_offset`, `_cdc_source_ts`, `_cdc_deleted`, and `_cdc_columns` (the column names the source row had). `_source_file` becomes `kafka://<topic>/<partition>@<offset>`.
4. Keep the latest event per key, then `MERGE INTO` the Bronze table by the contract key. A row changes only when the event's offset is newer than the row's, so reading the same events again changes nothing. A delete updates only the metadata columns, keeping the last values with `_cdc_deleted = true`.
5. Store the new offsets on the table, then run the table's checks and report to Dagster.

Each Bronze materialization reports: `source`, `topic`, `mode` (rebuild or incremental), `offsets_from`, `offsets_to`, `events`, `events_by_op`, `lag_after_read`, `deleted_rows`, and the connector state.

#### Schema drift

Events are parsed with the contract schema, so a column added to `ops` never becomes a Bronze column, and a dropped one becomes NULL. `_cdc_columns` keeps what the source actually sent, and the Bronze column checks read it:

| Change in `ops` | Check | Severity | Metadata |
| --- | --- | --- | --- |
| column added | `no_unexpected_columns` | WARN | `unexpected_columns`, `rows_with_unexpected_columns` |
| contract column dropped | `has_contract_columns` | ERROR | `missing_columns`, `rows_missing_columns` |

These are the same checks the CSV path uses, so agents read drift the same way for both sources. A drifted row keeps warning until its next change event or a contract change. Tables written before `_cdc_columns` existed get it through `ALTER TABLE ADD COLUMN` on their next merge.

#### Why offsets live on the Nessie branch

A run writes to `run-<id>`. Its offsets are a table property on that branch, so they reach `main` only in the same atomic merge as the data. A failed run, or an evaluation run that never publishes, leaves `main`'s offsets where they were, and the next run reads the same events again. There is no consumer group or checkpoint that could move ahead of the published data.

### Silver: changed keys only

`publish_silver_incremental` in `transformations/bronze_to_silver/common.py`:

- The Silver table property `novalake.cdc.processed_through` holds the newest Bronze `_ingestion_timestamp` that Silver has processed, across the entity and its contract parents.
- The scope is the keys whose Bronze rows changed after that watermark. Through the contract's foreign keys, it also includes rows whose parents changed: when a customer moves, their orders are validated again.
- Rows that rules evaluate together share a scope column. Order items use `order_id`, because the subtotal rule sums an order's lines.
- The job deletes the scope from Silver and quarantine, transforms the scope's live rows (deleted rows excluded), and appends the result. Then it stores the new watermark.
- With no watermark (the first CDC run), or with CSV-shaped Bronze, Silver rebuilds in full.

Gold still rebuilds every product: the aggregates take seconds.

### Source mode

| Where | Source |
| --- | --- |
| Dagster runs (`novalake_pipeline`, schedule) | `cdc` (`NOVALAKE_SOURCE` in Compose) |
| A run tagged `novalake/source=csv` or `cdc` | the tag |
| Evaluation runs with file faults (`novalake/raw_dir`) | always `csv` |
| Direct CLI runs (`run_job bronze`, `all`) | `csv` (default) |

A CSV run replaces Bronze with the file contents (no `_cdc_*` columns), and the next CDC run rebuilds Bronze from Kafka.

## Observability

| Signal | Where |
| --- | --- |
| Connector and task state | check `cdc_connector_running` (WARN) on every CDC Bronze table; Bronze metadata; `get_ingestion_status` |
| Events read per run, by operation | Bronze materialization metadata (`events`, `events_by_op`) |
| Offsets and lag | Bronze metadata (`offsets_from`, `offsets_to`, `lag_after_read`); `get_ingestion_status` (end, consumed on a ref, lag) |
| Source-side backlog | `get_ingestion_status`: replication slot active, WAL retained for it |
| Silver progress | Silver metadata (`mode`, `scope_size`, `watermark_from`); `get_ingestion_status` (`silver_watermark`) |

`get_ingestion_status(ref)` reports each part separately, so an unreachable Kafka or Connect shows up as an error field, not a failed call.

## Evaluation: a stopped feed

The feed fault `pause_connector` pauses the Debezium connector for the duration of a run tagged `novalake/source=cdc`. The harness resumes it when the run ends, including after errors. `cdc-setup` also resumes a paused connector on the next start.

| Scenario | Fault | Expected outcome | Root cause | Dataset | Evidence |
| --- | --- | --- | --- | --- | --- |
| `cdc_connector_paused` | connector paused | succeeded with warnings | `cdc_connector_down` | `all` | `bronze/<each entity>:cdc_connector_running` |
| `cdc_new_column_products` | `discount_code` added to `ops.products` and set on 50 rows | succeeded with warnings | `unexpected_columns` | `products` | `bronze/products:no_unexpected_columns` |

The dataset is `all` because the cause affects every entity's source, not one table. The agent prompt says so.

`add_source_column` waits until Debezium has published the changed rows before the run starts. When the run ends it drops the column and updates the same rows again without changing them. Their newer events, without the column, are what the next published run merges, so `main` stays clean.

## Operations

- Start: `run_job up`. It builds the images (Spark's Kafka jars, kafka-python) and starts Kafka, Kafka Connect, and `cdc-setup`. The first start seeds `ops` and snapshots it into Kafka (about 80,000 events).
- Simulate activity: `run_job simulate`. It creates new orders with items and payments, completes and ships orders, delivers shipments, cancels an order and deletes its payment, and moves customers.
- Load the changes: `run_job pipeline`.
- Inspect: the MCP tool `get_ingestion_status`, or `curl http://localhost:8083/connectors/novalake-ops/status`.
- A long connector outage makes Postgres retain WAL for the slot (`retained_wal_bytes`). Resume or fix the connector, and drop the slot if CDC is retired.
- `run_job reset` also deletes the Kafka volume. The next start seeds `ops` and snapshots it again.

## Verification (2026-12-02)

- Tests: 195 passed in the Dagster container (`run_job test`). They cover event parsing (timestamps, dates, decimals, booleans, deletes, tombstones), latest event per key, the read plan, the MERGE statement, Silver scope through parent changes, the connector check, the simulator's amounts against the Silver rules, the MCP tool with a fake probe, the source tag, and the feed fault. `ruff check` is clean.
- First CDC run (`ab1bff93`): Bronze rebuilt from the Debezium snapshot (customers 1,000, products 250, orders 15,000, order items 35,000, payments 16,800, shipments 12,367 events). Silver rebuilt in full. Published 24 tables.
- `run_job simulate` (seed 42): 25 orders created, 15 completed and shipped, 10 shipments delivered, 1 order cancelled and its payment deleted, 3 customers moved.
- Incremental run (`49b8b065`), 3 min 25 s:

  | Entity | Events read | Silver scope | Silver rows |
  | --- | --- | --- | --- |
  | customers | 3 (`u`) | 3 customers | 1,000 |
  | products | 0 | 0 | 250 |
  | orders | 41 (25 `c`, 16 `u`) | 80 orders | 15,025 |
  | order_items | 48 (`c`) | 80 orders | 35,048 |
  | payments | 38 (25 `c`, 12 `u`, 1 `d`) | 84 payments | 16,824 |
  | shipments | 25 (15 `c`, 10 `u`) | 71 shipments | 12,382 |

  The orders scope includes the orders of the three moved customers. Silver matched Postgres `ops` key by key for all six entities: same keys, same statuses and amounts; the deleted payment is gone from Silver and marked in Bronze. Gold rebuilt: 1,155 days, revenue 22,265,077.96 (was 22,234,502.95).
- `get_ingestion_status` on `main` after the run: connector RUNNING, slot active, lag 0 for every topic, and Silver watermarks set.
- Baseline evaluations (report `20261203T041430Z-baseline`): 7/7 scenarios passed, mean score 1.00. The six file scenarios still run on CSV, and `cdc_connector_paused` was diagnosed as `cdc_connector_down` on `all` with the six `cdc_connector_running` warnings. The harness resumed the connector afterwards (RUNNING), and only `main` remained in Nessie.
- The `mcp` container has to restart to load the new tool (`docker restart novalake-mcp`; `run_job up` does it when the image changes). After the restart it listed 12 tools.

### Schema drift (2026-12-03)

- Tests: 198 passed in the Dagster container. New tests cover `_cdc_columns` for added, dropped, and deleted rows, both column checks on CDC rows, and the `add_source_column` fault, including its undo after a failed run and its rejection of unsafe column names.
- Baseline evaluations (report `20261203T223718Z-baseline`): `cdc_new_column_products` and `cdc_connector_paused` both scored 1.00.
  - In run `a66b555e`, `bronze/products:no_unexpected_columns` warned with `{"unexpected_columns": ["discount_code"], "rows_with_unexpected_columns": {"discount_code": 50}, "source": "cdc"}`.
  - The products table, written before this change, got `_cdc_columns` through `ALTER TABLE` on the run's branch.
- After the scenario, `ops.products` had its original columns again.
- The next regular run (`02c0c002`) merged 100 product events: the 50 drifted updates and the 50 clean touches. The latest event per key won, both column checks passed on `main`, and the run published.

## Known Limits

- A column added to `ops` is reported (`no_unexpected_columns`), but its values are not kept in Bronze or `_raw_record`. They stay in the Kafka topic until the contract adds the column.
- One broker, one partition per topic, replication factor 1: a local platform, not production throughput or availability.
- Silver's scope follows contract foreign keys. A rule that reads other rows of the same entity must declare a scope column that groups them (as `order_items` does).
- Gold rebuilds in full on every run.
