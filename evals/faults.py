"""Faults injected into a copy of the raw CSV files, or into the CDC feed.

File faults: an evaluation never touches ``data/raw``: it copies the files to a work directory, applies
its faults there, and points the run at that directory (run tag ``novalake/raw_dir``). Faults are
deterministic (seeded), so a scenario breaks the data the same way every time.

Feed faults (Module 8): the run loads Bronze through change data capture (run tag ``novalake/source=cdc``)
while the fault is applied to the live feed, and the harness undoes it when the run ends:

- ``pause_connector`` pauses the Debezium connector, so Postgres changes stop reaching Kafka;
- ``add_source_column`` adds a column to an ``ops`` table and sets it on some rows, so their change events
  carry a column the contract does not know (schema drift). The undo drops the column and touches the same
  rows again: their newer events, without the column, are what the next published run merges;
- ``lower_wal_warning`` (ADR-025) lowers the retained WAL that the check ``replication_slot_wal_in_range``
  compares with, to ``params.bytes``, through the run tag ``novalake/wal_warn_bytes`` (evaluation job only). An
  evaluation cannot make Postgres retain gigabytes; with the threshold below what the slot really retains, the
  check sees what a slot near its limit looks like.
"""

import csv
import random
import re
import shutil
import time
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterator, List, Sequence, Tuple

from core.config import RAW_DATA_DIR

FILE_FAULTS = ("drop_column", "add_column", "delete_file", "truncate_file", "set_values")
FEED_FAULTS = ("pause_connector", "add_source_column", "lower_wal_warning")
ENTITY_FAULTS = FILE_FAULTS + ("add_source_column",)
FAULT_KINDS = FILE_FAULTS + FEED_FAULTS


@dataclass(frozen=True)
class Fault:
    kind: str
    entity: str = ""  # every fault except pause_connector and lower_wal_warning, which affect every entity
    params: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.kind not in FAULT_KINDS:
            raise ValueError(f"Unknown fault {self.kind!r}. Known faults: {', '.join(FAULT_KINDS)}")
        if self.kind in ENTITY_FAULTS and not self.entity:
            raise ValueError(f"Fault {self.kind!r} needs an entity")

    @property
    def on_feed(self) -> bool:
        return self.kind in FEED_FAULTS


def copy_raw_files(target: Path, source: Path = RAW_DATA_DIR) -> Path:
    target.mkdir(parents=True, exist_ok=True)
    for path in sorted(source.glob("*.csv")):
        shutil.copy2(path, target / path.name)
    return target


def _read(path: Path) -> List[List[str]]:
    with path.open(newline="", encoding="utf-8") as handle:
        return list(csv.reader(handle))


def _write(path: Path, rows: List[List[str]]) -> None:
    with path.open("w", newline="", encoding="utf-8") as handle:
        csv.writer(handle, lineterminator="\n").writerows(rows)


def _column_index(header: List[str], column: str, path: Path) -> int:
    if column not in header:
        raise ValueError(f"{path.name} has no column {column!r}")
    return header.index(column)


def apply_fault(raw_dir: Path, fault: Fault) -> None:
    path = raw_dir / f"{fault.entity}.csv"
    if not path.exists():
        raise FileNotFoundError(path)
    if fault.kind == "delete_file":
        path.unlink()
        return

    rows = _read(path)
    header, body = rows[0], rows[1:]
    if fault.kind == "truncate_file":
        _write(path, [header])
    elif fault.kind == "drop_column":
        index = _column_index(header, fault.params["column"], path)
        _write(path, [[value for i, value in enumerate(row) if i != index] for row in rows])
    elif fault.kind == "add_column":
        value = str(fault.params.get("value", ""))
        _write(path, [header + [fault.params["column"]]] + [row + [value] for row in body])
    elif fault.kind == "set_values":
        index = _column_index(header, fault.params["column"], path)
        rng = random.Random(fault.params.get("seed", 7))
        fraction = float(fault.params.get("fraction", 0.1))
        for row in body:
            if rng.random() < fraction:
                row[index] = str(fault.params["value"])
        _write(path, [header] + body)


def prepare_raw_dir(target: Path, faults: List[Fault], source: Path = RAW_DATA_DIR) -> Path:
    """Copy the raw files to ``target`` and apply the file ``faults`` to the copy."""
    copy_raw_files(target, source)
    for fault in faults:
        if not fault.on_feed:
            apply_fault(target, fault)
    return target


IDENTIFIER = re.compile(r"^[a-z_][a-z0-9_]*$")


class OpsSource:
    """The operational Postgres and the Kafka topics, for faults that change source rows."""

    def __init__(self, timeout: float = 90) -> None:
        self.timeout = timeout

    def _execute(self, statements: Sequence[Tuple[str, Sequence[Any]]]) -> None:
        """Run ``(sql, params)`` statements in one transaction."""
        import psycopg2

        from core.config import postgres_dsn

        with psycopg2.connect(postgres_dsn()) as connection, connection.cursor() as cursor:
            for sql, params in statements:
                cursor.execute(sql, params)

    def keys(self, entity: str, rows: int) -> List[str]:
        import psycopg2

        from core.config import postgres_dsn
        from core.contracts import load_contract

        key = load_contract().entities[entity].key[0]
        with psycopg2.connect(postgres_dsn()) as connection, connection.cursor() as cursor:
            cursor.execute(f"SELECT {key} FROM ops.{entity} ORDER BY {key} LIMIT %s", (rows,))
            return [row[0] for row in cursor.fetchall()]

    def end_offset(self, entity: str) -> int:
        from core import cdc

        partitions = cdc.topic_offsets([cdc.topic(entity)]).get(cdc.topic(entity), {})
        return sum(offsets["end"] for offsets in partitions.values())

    def wait_for_events(self, entity: str, since: int, count: int) -> None:
        """Wait until Debezium has published ``count`` events after offset ``since``."""
        deadline = time.monotonic() + self.timeout
        while self.end_offset(entity) < since + count:
            if time.monotonic() > deadline:
                raise TimeoutError(f"Debezium did not publish {count} events for ops.{entity} in {self.timeout:.0f}s")
            time.sleep(2)

    def add_column(self, entity: str, column: str, value: str, keys: Sequence[str]) -> None:
        from core.contracts import load_contract

        key = load_contract().entities[entity].key[0]
        self._execute([
            (f"ALTER TABLE ops.{entity} ADD COLUMN {column} TEXT", ()),
            (f"UPDATE ops.{entity} SET {column} = %s WHERE {key} = ANY(%s)", (value, list(keys))),
        ])

    def drop_column(self, entity: str, column: str, keys: Sequence[str]) -> None:
        from core.contracts import load_contract

        key = load_contract().entities[entity].key[0]
        self._execute([
            (f"ALTER TABLE ops.{entity} DROP COLUMN IF EXISTS {column}", ()),
            (f"UPDATE ops.{entity} SET {key} = {key} WHERE {key} = ANY(%s)", (list(keys),)),  # newer, clean events
        ])


@contextmanager
def _paused_connector(client: Any, timeout: float) -> Iterator[None]:
    from core import cdc

    client = client or cdc.ConnectClient()
    client.pause()
    deadline = time.monotonic() + timeout
    while client.status().state != "PAUSED" and time.monotonic() < deadline:
        time.sleep(1)
    try:
        yield
    finally:
        client.resume()


@contextmanager
def _source_column(fault: Fault, source: Any) -> Iterator[None]:
    column = str(fault.params["column"])
    if not IDENTIFIER.match(column):
        raise ValueError(f"Invalid column name {column!r}")
    source = source or OpsSource()
    keys = source.keys(fault.entity, int(fault.params.get("rows", 50)))
    since = source.end_offset(fault.entity)
    try:
        source.add_column(fault.entity, column, str(fault.params.get("value", "")), keys)
        source.wait_for_events(fault.entity, since, len(keys))
        yield
    finally:
        since = source.end_offset(fault.entity)
        source.drop_column(fault.entity, column, keys)
        source.wait_for_events(fault.entity, since, len(keys))


@contextmanager
def feed_faults(faults: Sequence[Fault], client: Any = None, source: Any = None, timeout: float = 60) -> Iterator[None]:
    """Apply the feed faults for the duration of a run, and always undo them."""
    with ExitStack() as stack:
        for fault in faults:
            if fault.kind == "pause_connector":
                stack.enter_context(_paused_connector(client, timeout))
            elif fault.kind == "add_source_column":
                stack.enter_context(_source_column(fault, source))
        yield
