"""Faults injected into a copy of the raw CSV files, or into the CDC feed.

File faults: an evaluation never touches ``data/raw``: it copies the files to a work directory, applies
its faults there, and points the run at that directory (run tag ``novalake/raw_dir``). Faults are
deterministic (seeded), so a scenario breaks the data the same way every time.

Feed faults (Module 8): the run loads Bronze through change data capture (run tag ``novalake/source=cdc``)
while the fault is applied to the live feed, and the harness undoes it when the run ends.
``pause_connector`` pauses the Debezium connector, so Postgres changes stop reaching Kafka.
"""

import csv
import random
import shutil
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterator, List, Sequence

from core.config import RAW_DATA_DIR

FILE_FAULTS = ("drop_column", "add_column", "delete_file", "truncate_file", "set_values")
FEED_FAULTS = ("pause_connector",)
FAULT_KINDS = FILE_FAULTS + FEED_FAULTS


@dataclass(frozen=True)
class Fault:
    kind: str
    entity: str = ""  # file faults only: feed faults affect every entity
    params: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.kind not in FAULT_KINDS:
            raise ValueError(f"Unknown fault {self.kind!r}. Known faults: {', '.join(FAULT_KINDS)}")
        if self.kind in FILE_FAULTS and not self.entity:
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


@contextmanager
def feed_faults(faults: Sequence[Fault], client: Any = None, timeout: float = 60) -> Iterator[None]:
    """Apply the feed faults for the duration of a run, and always undo them (resume the connector)."""
    if not any(fault.kind == "pause_connector" for fault in faults):
        yield
        return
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
