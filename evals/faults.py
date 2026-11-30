"""Faults injected into a copy of the raw CSV files.

An evaluation never touches ``data/raw``: it copies the files to a work directory, applies its
faults there, and points the run at that directory (run tag ``novalake/raw_dir``). Faults are
deterministic (seeded), so a scenario breaks the data the same way every time.
"""

import csv
import random
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List

from core.config import RAW_DATA_DIR

FAULT_KINDS = ("drop_column", "add_column", "delete_file", "truncate_file", "set_values")


@dataclass(frozen=True)
class Fault:
    kind: str
    entity: str
    params: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.kind not in FAULT_KINDS:
            raise ValueError(f"Unknown fault {self.kind!r}. Known faults: {', '.join(FAULT_KINDS)}")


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
    """Copy the raw files to ``target`` and apply ``faults`` to the copy."""
    copy_raw_files(target, source)
    for fault in faults:
        apply_fault(target, fault)
    return target
