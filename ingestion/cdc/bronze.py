"""CDC ingestion into Bronze (Module 8, ADR-019): Debezium change events from Kafka, MERGEd by primary key.

A Bronze CDC table holds the current state of the source table, one row per key, with every contract
column as a string in the same text form as the raw CSV files, so Silver transforms are the same for
both sources. Deleted source rows stay as tombstoned rows (``_cdc_deleted``); Silver drops them.

Technical columns, added after ``_ingestion_timestamp`` and ``_source_file``:

- ``_cdc_op``: the last Debezium operation applied to the row (``r`` snapshot, ``c`` insert, ``u`` update, ``d`` delete);
- ``_cdc_offset``: its Kafka offset (a later offset wins, so applying an event twice changes nothing);
- ``_cdc_source_ts``: when the change happened in Postgres;
- ``_cdc_deleted``: the source row was deleted.

``_ingestion_timestamp`` is the time the row last changed in Bronze: incremental Silver uses it as its watermark.
"""

import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

from pyspark.sql import Column, DataFrame, SparkSession
from pyspark.sql import functions as F
from pyspark.sql.types import (
    BooleanType,
    DataType,
    IntegerType,
    LongType,
    StringType,
    StructField,
    StructType,
)
from pyspark.sql.window import Window

from core import cdc
from core.config import KAFKA_BOOTSTRAP_SERVERS
from core.contracts import Dataset, load_contract
from core.jobs import spark_job
from core.spark import (
    ensure_namespace,
    get_logger,
    set_table_property,
    table_exists,
    table_identifier,
    table_property,
    write_iceberg_table,
)

CDC_OP = "_cdc_op"
CDC_OFFSET = "_cdc_offset"
CDC_SOURCE_TS = "_cdc_source_ts"
CDC_DELETED = "_cdc_deleted"
# The columns the source row had, as Debezium sent them (NULL for deletes). Events are parsed with the
# contract schema, so this is where a column added to or dropped from ops shows up (schema drift).
CDC_SOURCE_COLUMNS = "_cdc_columns"
CDC_COLUMNS = (CDC_OP, CDC_OFFSET, CDC_SOURCE_TS, CDC_DELETED, CDC_SOURCE_COLUMNS)
METADATA_COLUMNS = ("_ingestion_timestamp", "_source_file", *CDC_COLUMNS)

DELETE = "d"

# How Debezium's JSON converter writes each contract type (decimal.handling.mode=string,
# time.precision.mode=adaptive_time_microseconds).
DEBEZIUM_JSON_TYPES: Dict[str, DataType] = {
    "string": StringType(),
    "date": IntegerType(),  # days since 1970-01-01
    "timestamp": LongType(),  # microseconds since 1970-01-01, the local wall time of a TIMESTAMP column
    "boolean": BooleanType(),
    "int": IntegerType(),
}


def debezium_type(contract_type: str) -> DataType:
    if contract_type.startswith("decimal"):
        return StringType()
    return DEBEZIUM_JSON_TYPES[contract_type]


def row_schema(dataset: Dataset) -> StructType:
    return StructType([StructField(column.name, debezium_type(column.type)) for column in dataset.columns])


def event_schema(dataset: Dataset) -> StructType:
    row = row_schema(dataset)
    return StructType(
        [
            StructField("before", row),
            StructField("after", row),
            StructField("op", StringType()),
            StructField("ts_ms", LongType()),
            StructField("source", StructType([StructField("ts_ms", LongType()), StructField("lsn", LongType())])),
        ]
    )


def key_schema(dataset: Dataset) -> StructType:
    return StructType([StructField(column, StringType()) for column in dataset.key])


def _two_digits(value: Column) -> Column:
    return F.lpad(value.cast("int").cast("string"), 2, "0")


def as_source_text(value: Column, contract_type: str) -> Column:
    """A Debezium JSON value in the text form of the raw CSV files (what Silver parses).

    Timestamps are rebuilt from microseconds with arithmetic, not with the session time zone: a Postgres
    TIMESTAMP has no zone, and Debezium encodes its wall time as if it were UTC.
    """
    if contract_type == "timestamp":
        seconds = F.floor(value / F.lit(1_000_000))
        days = F.floor(seconds / F.lit(86_400))
        of_day = seconds - days * F.lit(86_400)
        date = F.date_add(F.lit("1970-01-01").cast("date"), days.cast("int"))
        clock = F.concat_ws(
            ":",
            _two_digits(F.floor(of_day / F.lit(3_600))),
            _two_digits(F.floor((of_day % F.lit(3_600)) / F.lit(60))),
            _two_digits(of_day % F.lit(60)),
        )
        return F.when(value.isNull(), F.lit(None)).otherwise(F.concat(F.date_format(date, "yyyy-MM-dd"), F.lit(" "), clock))
    if contract_type == "date":
        return F.date_format(F.date_add(F.lit("1970-01-01").cast("date"), value), "yyyy-MM-dd")
    if contract_type == "boolean":
        return F.lower(value.cast("string"))
    return value.cast("string")


def change_events(kafka_df: DataFrame, entity: str) -> DataFrame:
    """Kafka records of an entity's topic as Bronze rows, one per change event (tombstones dropped).

    A delete carries only the key (the table's replica identity), so its other columns are NULL.
    """
    dataset = load_contract().entities[entity]
    parsed = kafka_df.filter(F.col("value").isNotNull()).select(
        F.from_json(F.col("key").cast("string"), key_schema(dataset)).alias("k"),
        F.from_json(F.col("value").cast("string"), event_schema(dataset)).alias("e"),
        F.col("topic"),
        F.col("partition"),
        F.col("offset"),
        F.col("value").cast("string").alias("v"),
    )
    is_delete = F.col("e.op") == F.lit(DELETE)
    columns = []
    for column in dataset.columns:
        if column.name in dataset.key:
            value = F.coalesce(F.col(f"e.after.{column.name}").cast("string"), F.col(f"k.{column.name}"))
            columns.append(value.alias(column.name))
        else:
            value = F.when(is_delete, F.lit(None)).otherwise(F.col(f"e.after.{column.name}"))
            columns.append(as_source_text(value, column.type).cast("string").alias(column.name))
    return parsed.select(
        *columns,
        F.current_timestamp().alias("_ingestion_timestamp"),
        F.concat(F.lit("kafka://"), F.col("topic"), F.lit("/"), F.col("partition"), F.lit("@"), F.col("offset")).alias(
            "_source_file"
        ),
        F.col("e.op").alias(CDC_OP),
        F.col("offset").cast("long").alias(CDC_OFFSET),
        F.timestamp_millis(F.coalesce(F.col("e.source.ts_ms"), F.col("e.ts_ms"))).alias(CDC_SOURCE_TS),
        is_delete.alias(CDC_DELETED),
        F.array_sort(F.json_object_keys(F.get_json_object(F.col("v"), "$.after"))).alias(CDC_SOURCE_COLUMNS),
    )


def add_missing_columns(spark: Any, identifier: str, batch: DataFrame) -> List[str]:
    """Add the batch's technical columns a Bronze table written by an earlier version lacks (before MERGE)."""
    existing = set(spark.table(identifier).columns)
    added = []
    for field in batch.schema.fields:
        if field.name.startswith("_") and field.name not in existing:
            spark.sql(f"ALTER TABLE {identifier} ADD COLUMN {field.name} {field.dataType.simpleString()}")
            added.append(field.name)
    return added


def latest_per_key(events: DataFrame, key: Sequence[str]) -> DataFrame:
    """The last event per key in a batch (Kafka keeps one key in one partition, ordered by offset)."""
    window = Window.partitionBy(*key).orderBy(F.col(CDC_OFFSET).desc())
    return events.withColumn("_event_rank", F.row_number().over(window)).filter("_event_rank = 1").drop("_event_rank")


def merge_statement(target: str, source_view: str, key: Sequence[str], columns: Sequence[str]) -> str:
    """Upsert the batch into Bronze. A newer offset wins; a delete marks the row instead of removing it."""
    on = " AND ".join(f"t.{column} = s.{column}" for column in key)
    newer = f"s.{CDC_OFFSET} > t.{CDC_OFFSET}"
    delete_update = ", ".join(
        f"t.{column} = s.{column}" for column in ("_ingestion_timestamp", "_source_file", *CDC_COLUMNS)
    )
    insert_columns = ", ".join(columns)
    insert_values = ", ".join(f"s.{column}" for column in columns)
    return (
        f"MERGE INTO {target} t USING {source_view} s ON {on} "
        f"WHEN MATCHED AND {newer} AND s.{CDC_OP} = '{DELETE}' THEN UPDATE SET {delete_update} "
        f"WHEN MATCHED AND {newer} THEN UPDATE SET * "
        f"WHEN NOT MATCHED AND s.{CDC_OP} <> '{DELETE}' THEN INSERT ({insert_columns}) VALUES ({insert_values})"
    )


def rebuild_reason(
    stored: Optional[Dict[int, int]],
    partitions: Dict[int, Dict[str, int]],
    loaded_at_ms: Optional[int] = None,
    now_ms: Optional[int] = None,
    retention_ms: Optional[int] = None,
    stored_topic_id: Optional[str] = None,
    topic_id: Optional[str] = None,
) -> Optional[str]:
    """Why Bronze must be rebuilt from the start of the topic, or None to resume from its offsets.

    - nothing was consumed yet;
    - the topic is not the one Bronze read (ADR-025): its Kafka id changed, for example after a restore or a lost
      Kafka volume. A recreated topic that already grew past the stored offsets would otherwise be resumed in the
      middle. Tables loaded before ADR-025 have no stored id: they keep loading and store it;
    - a stored offset is past the end of its partition (the topic was recreated);
    - the last load is older than the topic's delete retention (ADR-024): compaction may have removed the
      tombstone of a key deleted since, so resuming would keep the deleted row. Environments other than
      production can go that long without a run.
    """
    if stored is None:
        return "first_load"
    if stored_topic_id and topic_id and stored_topic_id != topic_id:
        return "topic_recreated"
    if any(stored.get(p, 0) > offsets["end"] for p, offsets in partitions.items()):
        return "topic_recreated"
    if None not in (loaded_at_ms, now_ms, retention_ms) and now_ms - loaded_at_ms > retention_ms:
        return "older_than_delete_retention"
    return None


def plan_read(
    stored: Optional[Dict[int, int]],
    partitions: Dict[int, Dict[str, int]],
    loaded_at_ms: Optional[int] = None,
    now_ms: Optional[int] = None,
    retention_ms: Optional[int] = None,
    stored_topic_id: Optional[str] = None,
    topic_id: Optional[str] = None,
) -> Tuple[Dict[int, int], bool]:
    """Starting offset per partition, and whether Bronze must be rebuilt from the start of the topic
    (``rebuild_reason``)."""
    if rebuild_reason(stored, partitions, loaded_at_ms, now_ms, retention_ms, stored_topic_id, topic_id) is not None:
        return {p: offsets["earliest"] for p, offsets in partitions.items()}, True
    return {p: max(stored.get(p, offsets["earliest"]), offsets["earliest"]) for p, offsets in partitions.items()}, False


def read_topic(spark: SparkSession, topic_name: str, start: Dict[int, int], end: Dict[int, int]) -> DataFrame:
    def as_json(offsets: Dict[int, int]) -> str:
        import json

        return json.dumps({topic_name: {str(p): o for p, o in offsets.items()}})

    return (
        spark.read.format("kafka")
        .option("kafka.bootstrap.servers", KAFKA_BOOTSTRAP_SERVERS)
        .option("subscribe", topic_name)
        .option("startingOffsets", as_json(start))
        .option("endingOffsets", as_json(end))
        # Compaction removes superseded events between offsets; that is expected, not data loss.
        .option("failOnDataLoss", "false")
        .load()
    )


def _int_or_none(text: Optional[str]) -> Optional[int]:
    try:
        return int(text) if text else None
    except ValueError:
        return None


def rebuilt_at(spark: SparkSession, identifier: str) -> str:
    """The latest ``_ingestion_timestamp`` of a rebuilt Bronze table, in the Silver watermark's format (the time
    of the rebuild when the table is empty)."""
    stamp = spark.table(identifier).agg(F.date_format(F.max("_ingestion_timestamp"), cdc.WATERMARK_FORMAT)).collect()[0][0]
    return stamp or spark.sql(f"SELECT date_format(current_timestamp(), '{cdc.WATERMARK_FORMAT}')").collect()[0][0]


def event_counts(events: DataFrame) -> Dict[str, int]:
    return {row[CDC_OP]: row["count"] for row in events.groupBy(CDC_OP).count().collect()}


def ingest_cdc_to_bronze(entity: str) -> None:
    """Read the entity's change events since the offsets stored on Bronze and MERGE them in."""
    logger = get_logger(f"novalake.jobs.ingestion.{entity}_bronze_cdc")
    dataset = load_contract().entities[entity]
    topic_name = cdc.topic(entity)
    identifier = table_identifier("bronze", entity)

    with spark_job(f"novalake_load_{entity}_to_bronze_cdc", logger) as job:
        # The connector's state does not stop the load: Kafka keeps what it already captured, and the
        # cdc_connector_running check (WARN) reports a stopped or failed connector on the table.
        status = connector_status()
        offsets = cdc.topic_offsets([topic_name]).get(topic_name)
        if not offsets:
            raise cdc.CdcError(
                f"Kafka topic {topic_name} does not exist: connector {cdc.CONNECTOR_NAME} is {status.state} "
                f"and has not captured ops.{entity} (run the cdc-setup service)."
            )

        stored, loaded_at, stored_topic_id = None, None, None
        if table_exists(job.spark, identifier) and CDC_OP in job.spark.table(identifier).columns:
            stored = cdc.decode_offsets(table_property(job.spark, identifier, cdc.OFFSETS_PROPERTY), topic_name)
            loaded_at = _int_or_none(table_property(job.spark, identifier, cdc.LOADED_AT_PROPERTY))
            stored_topic_id = table_property(job.spark, identifier, cdc.TOPIC_ID_PROPERTY)
        topic_id = cdc.topic_ids([topic_name]).get(topic_name)
        now_ms = int(time.time() * 1000)
        retention_ms = cdc.delete_retention_ms()
        reason = rebuild_reason(stored, offsets, loaded_at, now_ms, retention_ms, stored_topic_id, topic_id)
        start, rebuild = plan_read(stored, offsets, loaded_at, now_ms, retention_ms, stored_topic_id, topic_id)
        end = {p: o["end"] for p, o in offsets.items()}

        events = change_events(read_topic(job.spark, topic_name, start, end), entity).cache()
        counts = event_counts(events)
        batch = latest_per_key(events, dataset.key)
        columns = [*dataset.column_names, *METADATA_COLUMNS]

        if rebuild:
            ensure_namespace(job.spark, "bronze")
            live = batch.filter(~F.col(CDC_DELETED)).select(*columns)
            write_iceberg_table(live, "bronze", entity)
            # Silver compares this with its watermark: rows deleted by the rebuild are gone from Bronze, so an
            # incremental Silver would never see them (transformations/bronze_to_silver/common.py).
            set_table_property(job.spark, identifier, cdc.REBUILT_AT_PROPERTY, rebuilt_at(job.spark, identifier))
        elif sum(counts.values()):
            add_missing_columns(job.spark, identifier, batch.select(*columns))
            batch.select(*columns).createOrReplaceTempView("cdc_batch")
            job.spark.sql(merge_statement(identifier, "cdc_batch", dataset.key, columns))
        set_table_property(job.spark, identifier, cdc.OFFSETS_PROPERTY, cdc.encode_offsets(topic_name, end))
        set_table_property(job.spark, identifier, cdc.LOADED_AT_PROPERTY, str(now_ms))
        if topic_id:
            set_table_property(job.spark, identifier, cdc.TOPIC_ID_PROPERTY, topic_id)
        events.unpersist()

        after = cdc.topic_offsets([topic_name]).get(topic_name, offsets)
        report: Dict[str, Any] = {
            "source": "cdc",
            "topic": topic_name,
            "mode": "rebuild" if rebuild else "incremental",
            "rebuild_reason": reason,
            "topic_id": topic_id,
            "offsets_from": {str(p): o for p, o in start.items()},
            "offsets_to": {str(p): o for p, o in end.items()},
            "events": sum(counts.values()),
            "events_by_op": counts,
            "lag_after_read": cdc.lag(end, after),
            "connector": status.summary(),
        }
        job.report("bronze", entity, describe_bronze, metadata=report)
        logger.info(
            "CDC %s: %s %d events %s, offsets %s -> %s, connector %s",
            entity,
            report["mode"],
            report["events"],
            counts,
            start,
            end,
            status.state,
        )


def describe_bronze(df: DataFrame) -> Dict[str, Any]:
    return {"deleted_rows": df.filter(F.col(CDC_DELETED)).count()} if CDC_DELETED in df.columns else {}


def connector_status() -> cdc.ConnectorStatus:
    """The connector's state, or UNREACHABLE when Kafka Connect does not answer."""
    try:
        return cdc.ConnectClient().status()
    except cdc.CdcError:
        return cdc.ConnectorStatus(cdc.CONNECTOR_NAME, "UNREACHABLE")
