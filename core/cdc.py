"""Change data capture from the operational Postgres (Module 8, ADR-019).

Debezium reads the write-ahead log of the ``ops`` schema and publishes one Kafka topic per table
(``novalake.ops.<entity>``, compacted: the latest event per key is always kept). Bronze jobs read each
topic from the offset they consumed last up to the current end and MERGE the changes into
``novalake.bronze.<entity>`` (``ingestion/cdc/bronze.py``).

Where offsets live: as a property of the Bronze table, written on the run's Nessie branch. A failed or
unpublished run never moves ``main``'s offsets, so its events are read again by the next run; the MERGE
is idempotent (newer Kafka offset wins), so reading an event twice changes nothing.

This module has no Spark dependency: the MCP server, the evaluation harness, and the setup scripts use it.
"""

import json
import os
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional

from core.config import KAFKA_BOOTSTRAP_SERVERS, KAFKA_CONNECT_URL, postgres_dsn

CONNECTOR_NAME = "novalake-ops"
TOPIC_PREFIX = "novalake"
SOURCE_SCHEMA = "ops"
SLOT_NAME = "novalake_cdc"
PUBLICATION_NAME = "novalake_cdc"

# Table properties written by the CDC jobs.
OFFSETS_PROPERTY = "novalake.cdc.offsets"  # Bronze: {"topic": ..., "partitions": {"0": next offset}}
WATERMARK_PROPERTY = "novalake.cdc.processed_through"  # Silver: Bronze _ingestion_timestamp already processed
# Bronze (ADR-024): when it last read its topic (epoch milliseconds), and the latest _ingestion_timestamp of its
# last rebuild (the format of the Silver watermark). An environment that has not read its topic for longer than
# the delete retention may have missed tombstones, so it rebuilds; Silver rebuilds after a Bronze rebuild.
LOADED_AT_PROPERTY = "novalake.cdc.loaded_at"
# Spark date_format pattern of the watermark and of rebuilt_at: formatted and compared in the session time zone.
WATERMARK_FORMAT = "yyyy-MM-dd HH:mm:ss.SSSSSS"
REBUILT_AT_PROPERTY = "novalake.cdc.rebuilt_at"
# Bronze (ADR-025): the Kafka id of the topic its offsets belong to. An offset alone cannot tell a topic recreated
# from ops (after a restore, or a lost Kafka volume) from the one Bronze read: a new topic that grew past the
# stored offset would be resumed in the middle, silently skipping events.
TOPIC_ID_PROPERTY = "novalake.cdc.topic_id"

# ADR-025: a heartbeat the replication slot can confirm. Without it the slot advances only when an ops table
# changes, while the other databases of the server keep writing WAL. The logical decoding message creates no
# table, and message.prefix.exclude.list keeps it out of Kafka.
HEARTBEAT_INTERVAL_MS = 60_000
HEARTBEAT_PREFIX = "novalake-heartbeat"
HEARTBEAT_QUERY = f"SELECT pg_logical_emit_message(true, '{HEARTBEAT_PREFIX}', '')"
# The check of retained WAL compares with this many bytes (the run tag novalake/wal_warn_bytes lowers it for an
# evaluation scenario: an evaluation cannot make Postgres retain gigabytes).
WAL_WARN_BYTES_ENV_VAR = "NOVALAKE_CDC_WAL_WARN_BYTES"

# How long Kafka keeps a deleted key's tombstone after compaction (ADR-024 spike addendum: 24 hours by default,
# shorter than an environment may go without a run).
DELETE_RETENTION_DAYS_ENV_VAR = "NOVALAKE_CDC_DELETE_RETENTION_DAYS"
DEFAULT_DELETE_RETENTION_DAYS = 30

RUNNING = "RUNNING"


class CdcError(RuntimeError):
    """The change feed cannot be read: Kafka, Kafka Connect, or the connector is missing or broken."""


def topic(entity: str) -> str:
    return f"{TOPIC_PREFIX}.{SOURCE_SCHEMA}.{entity}"


def delete_retention_ms() -> int:
    """How long compacted topics keep tombstones: ``NOVALAKE_CDC_DELETE_RETENTION_DAYS`` (default 30)."""
    days = int(os.getenv(DELETE_RETENTION_DAYS_ENV_VAR, str(DEFAULT_DELETE_RETENTION_DAYS)))
    if days < 1:
        raise ValueError(f"{DELETE_RETENTION_DAYS_ENV_VAR} must be at least 1 day")
    return days * 24 * 3600 * 1000


def topic_settings() -> Dict[str, str]:
    """Topic configuration the CDC topics must have (new topics get it from the connector, existing ones from
    ``ensure_topic_settings``)."""
    return {"delete.retention.ms": str(delete_retention_ms())}


def connector_config(entities: Iterable[str], dsn: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    """Debezium Postgres connector for the ``ops`` tables.

    - pgoutput and a filtered publication: no server plugin to install, only the contract tables.
    - decimals as strings, so NUMERIC(12,2) keeps its exact value; timestamps as microseconds since the epoch.
    - compacted topics with infinite retention of the latest event per key: Bronze can always be rebuilt;
      tombstones are kept ``delete_retention_ms`` (ADR-024), so an environment that loads within it sees deletes.
    """
    dsn = dsn or _dsn_parts()
    return {
        "connector.class": "io.debezium.connector.postgresql.PostgresConnector",
        "tasks.max": "1",
        "database.hostname": dsn["host"],
        "database.port": dsn["port"],
        "database.user": dsn["user"],
        "database.password": dsn["password"],
        "database.dbname": dsn["dbname"],
        "topic.prefix": TOPIC_PREFIX,
        "schema.include.list": SOURCE_SCHEMA,
        "table.include.list": ",".join(f"{SOURCE_SCHEMA}.{entity}" for entity in entities),
        "plugin.name": "pgoutput",
        "slot.name": SLOT_NAME,
        "publication.name": PUBLICATION_NAME,
        "publication.autocreate.mode": "filtered",
        "snapshot.mode": "initial",
        "decimal.handling.mode": "string",
        "time.precision.mode": "adaptive_time_microseconds",
        "tombstones.on.delete": "true",
        "heartbeat.interval.ms": str(HEARTBEAT_INTERVAL_MS),
        "heartbeat.action.query": HEARTBEAT_QUERY,
        "message.prefix.exclude.list": HEARTBEAT_PREFIX,
        "key.converter": "org.apache.kafka.connect.json.JsonConverter",
        "key.converter.schemas.enable": "false",
        "value.converter": "org.apache.kafka.connect.json.JsonConverter",
        "value.converter.schemas.enable": "false",
        "topic.creation.default.replication.factor": "1",
        "topic.creation.default.partitions": "1",
        "topic.creation.default.cleanup.policy": "compact",
        **{f"topic.creation.default.{key}": value for key, value in topic_settings().items()},
    }


def _dsn_parts() -> Dict[str, str]:
    return dict(part.split("=", 1) for part in postgres_dsn().split())


# --- Kafka Connect ------------------------------------------------------------------------------


@dataclass
class ConnectorStatus:
    name: str
    state: str  # RUNNING, PAUSED, FAILED, UNASSIGNED, STOPPED, or MISSING when it is not registered
    tasks: List[Dict[str, Any]] = field(default_factory=list)

    @property
    def running(self) -> bool:
        return self.state == RUNNING and bool(self.tasks) and all(task.get("state") == RUNNING for task in self.tasks)

    def summary(self) -> Dict[str, Any]:
        """State plus the first line of each failed task's trace (the full trace is in Kafka Connect)."""
        return {
            "connector": self.name,
            "state": self.state,
            "running": self.running,
            "tasks": [
                {
                    "id": task.get("id"),
                    "state": task.get("state"),
                    **({"error": str(task["trace"]).splitlines()[0][:500]} if task.get("trace") else {}),
                }
                for task in self.tasks
            ],
        }


class ConnectClient:
    """The Kafka Connect REST API, for the NovaLake connector."""

    def __init__(self, url: str = KAFKA_CONNECT_URL, timeout: float = 10.0) -> None:
        self.url = url.rstrip("/")
        self.timeout = timeout

    def _request(self, method: str, path: str, body: Optional[Dict[str, Any]] = None) -> Any:
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(
            f"{self.url}{path}", data=data, method=method, headers={"Content-Type": "application/json"}
        )
        with urllib.request.urlopen(request, timeout=self.timeout) as response:
            text = response.read().decode("utf-8")
        return json.loads(text) if text else None

    def status(self, name: str = CONNECTOR_NAME) -> ConnectorStatus:
        try:
            payload = self._request("GET", f"/connectors/{name}/status")
        except urllib.error.HTTPError as error:
            if error.code == 404:
                return ConnectorStatus(name, "MISSING")
            raise CdcError(f"Kafka Connect at {self.url} returned HTTP {error.code}") from error
        except (urllib.error.URLError, OSError) as error:
            raise CdcError(f"Kafka Connect at {self.url} is unreachable: {error}") from error
        return ConnectorStatus(name, payload["connector"]["state"], payload.get("tasks", []))

    def put_config(self, config: Dict[str, str], name: str = CONNECTOR_NAME) -> None:
        """Create the connector or update its configuration (idempotent)."""
        self._request("PUT", f"/connectors/{name}/config", config)

    def pause(self, name: str = CONNECTOR_NAME) -> None:
        self._request("PUT", f"/connectors/{name}/pause")

    def resume(self, name: str = CONNECTOR_NAME) -> None:
        self._request("PUT", f"/connectors/{name}/resume")

    def ready(self) -> bool:
        try:
            self._request("GET", "/connectors")
            return True
        except (urllib.error.URLError, OSError, ValueError):
            return False


# --- Kafka offsets ------------------------------------------------------------------------------


def topic_offsets(topics: Iterable[str], bootstrap: str = KAFKA_BOOTSTRAP_SERVERS) -> Dict[str, Dict[int, Dict[str, int]]]:
    """``{topic: {partition: {"earliest": n, "end": m}}}`` for the topics that exist (missing topics are left out)."""
    from kafka import KafkaConsumer, TopicPartition
    from kafka.errors import KafkaError

    try:
        consumer = KafkaConsumer(bootstrap_servers=bootstrap, request_timeout_ms=15000)
    except KafkaError as error:
        raise CdcError(f"Kafka at {bootstrap} is unreachable: {error}") from error
    try:
        result: Dict[str, Dict[int, Dict[str, int]]] = {}
        existing = consumer.topics()
        for name in topics:
            if name not in existing:
                continue
            partitions = [TopicPartition(name, p) for p in sorted(consumer.partitions_for_topic(name) or ())]
            earliest = consumer.beginning_offsets(partitions)
            end = consumer.end_offsets(partitions)
            result[name] = {tp.partition: {"earliest": earliest[tp], "end": end[tp]} for tp in partitions}
        return result
    finally:
        consumer.close()


def ensure_topic_settings(topics: Iterable[str], bootstrap: str = KAFKA_BOOTSTRAP_SERVERS) -> List[str]:
    """Apply ``topic_settings`` to the existing topics (incrementally: other topic settings, such as the
    compact cleanup policy, are kept). Returns the topics changed."""
    from kafka import KafkaAdminClient
    from kafka.admin import ConfigResource, ConfigResourceType
    from kafka.errors import KafkaError

    existing = set(topic_offsets(topics, bootstrap))
    names = [name for name in topics if name in existing]
    if not names:
        return []
    try:
        admin = KafkaAdminClient(bootstrap_servers=bootstrap, request_timeout_ms=15000)
    except KafkaError as error:
        raise CdcError(f"Kafka at {bootstrap} is unreachable: {error}") from error
    try:
        admin.alter_configs(
            [ConfigResource(ConfigResourceType.TOPIC, name, configs=topic_settings()) for name in names]
        )
    finally:
        admin.close()
    return names


def encode_offsets(topic_name: str, next_offsets: Dict[int, int]) -> str:
    return json.dumps({"topic": topic_name, "partitions": {str(p): o for p, o in sorted(next_offsets.items())}})


def decode_offsets(text: Optional[str], topic_name: str) -> Optional[Dict[int, int]]:
    """Next offset per partition stored on a Bronze table, or None (no CDC load yet, or another topic)."""
    if not text:
        return None
    try:
        value = json.loads(text)
    except ValueError:
        return None
    if value.get("topic") != topic_name:
        return None
    return {int(p): int(o) for p, o in value.get("partitions", {}).items()}


def lag(next_offsets: Optional[Dict[int, int]], partitions: Dict[int, Dict[str, int]]) -> int:
    """Events in the topic that the stored offsets have not consumed yet."""
    total = 0
    for partition, offsets in partitions.items():
        consumed = (next_offsets or {}).get(partition, offsets["earliest"])
        total += max(offsets["end"] - max(consumed, offsets["earliest"]), 0)
    return total


# --- Postgres ---------------------------------------------------------------------------------


# ADR-025: Postgres keeps at most this much WAL for the slot (max_slot_wal_keep_size); past it the slot is dropped
# and the connector takes a new snapshot. Health warns at half of it.
WAL_LIMIT_BYTES = 2 * 1024**3
WAL_WARN_BYTES = WAL_LIMIT_BYTES // 2


def wal_warn_bytes() -> int:
    configured = os.getenv(WAL_WARN_BYTES_ENV_VAR, "").strip()
    return int(configured) if configured else WAL_WARN_BYTES


def replication_slot(dsn: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """The Debezium replication slot: whether it is active, how much WAL Postgres keeps on disk for it (from its
    restart position: what ``max_slot_wal_keep_size`` limits), how much of that the connector has not confirmed
    yet, and Postgres's ``wal_status`` (``lost`` means the slot passed the limit and needs a new snapshot)."""
    import psycopg2

    with psycopg2.connect(dsn or postgres_dsn(), connect_timeout=10) as connection, connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT slot_name, active, confirmed_flush_lsn::text,
                   pg_wal_lsn_diff(pg_current_wal_lsn(), restart_lsn)::bigint,
                   pg_wal_lsn_diff(pg_current_wal_lsn(), confirmed_flush_lsn)::bigint,
                   wal_status
            FROM pg_replication_slots WHERE slot_name = %s
            """,
            (SLOT_NAME,),
        )
        row = cursor.fetchone()
    if row is None:
        return None
    return {"slot": row[0], "active": row[1], "confirmed_flush_lsn": row[2], "retained_wal_bytes": row[3],
            "unconfirmed_wal_bytes": row[4], "wal_status": row[5]}


def topic_ids(topics: Iterable[str], bootstrap: str = KAFKA_BOOTSTRAP_SERVERS) -> Dict[str, str]:
    """Kafka's id of each topic that exists (a topic deleted and created again gets a new one)."""
    from kafka import KafkaAdminClient
    from kafka.errors import KafkaError

    try:
        admin = KafkaAdminClient(bootstrap_servers=bootstrap, request_timeout_ms=15000)
    except KafkaError as error:
        raise CdcError(f"Kafka at {bootstrap} is unreachable: {error}") from error
    try:
        described = admin.describe_topics(list(topics))
    finally:
        admin.close()
    return {item["topic"] if "topic" in item else item["name"]: str(item["topic_id"])
            for item in described if not item.get("error_code") and item.get("topic_id")}


# --- Table properties on a Nessie reference (no Spark) -----------------------------------------


def table_properties(namespace: str, table: str, ref: str = "main") -> Dict[str, str]:
    """Iceberg table properties on a Nessie branch, through the Iceberg REST catalog; {} if the table is missing."""
    from urllib.parse import quote

    from core.config import CATALOG_URI

    url = f"{CATALOG_URI}/v1/{quote(ref, safe='')}/namespaces/{namespace}/tables/{table}"
    try:
        with urllib.request.urlopen(url, timeout=15) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return {}
        raise CdcError(f"Iceberg REST catalog returned HTTP {error.code} for {namespace}.{table} on {ref}") from error
    except (urllib.error.URLError, OSError) as error:
        raise CdcError(f"Iceberg REST catalog at {CATALOG_URI} is unreachable: {error}") from error
    return dict(payload.get("metadata", {}).get("properties", {}))


class CdcProbe:
    """Live CDC facts for observability (the MCP server): each call reaches one service."""

    def connector(self) -> ConnectorStatus:
        return ConnectClient().status()

    def offsets(self, topics: Iterable[str]) -> Dict[str, Dict[int, Dict[str, int]]]:
        return topic_offsets(topics)

    def slot(self) -> Optional[Dict[str, Any]]:
        return replication_slot()

    def properties(self, namespace: str, table: str, ref: str) -> Dict[str, str]:
        return table_properties(namespace, table, ref)
