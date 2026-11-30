"""The NovaLake data contract (``metadata/datasets.yaml``) as typed objects (ADR-014).

The contract drives the pipeline instead of only documenting it:

- Bronze ingestion reads each entity's ``file_path`` and checks its columns;
- Silver baseline quality rules are generated from column constraints (``Column.rules``);
- Silver and Gold tables are checked against the contract schema after every write;
- Dagster takes asset owners and freshness policies from it;
- ``compare`` classifies contract changes, and CI rejects breaking changes without a major version bump.

This module has no Spark or Dagster dependency, so the orchestrator, CI scripts, and agents can use it.
"""

import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import yaml

from core.config import PROJECT_ROOT

CONTRACT_PATH = PROJECT_ROOT / "metadata" / "datasets.yaml"

ENTITY = "entity"
DATA_PRODUCT = "data_product"

# Rule kinds a Silver job turns into Spark conditions (transformations/bronze_to_silver/common.py).
PATTERN = "pattern"
ALLOWED_VALUES = "allowed_values"
RANGE = "range"
NOT_NULL = "not_null"

_VERSION = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")


@dataclass(frozen=True)
class ColumnRule:
    """A record-level rule generated from a column constraint. ``name`` is what lands in ``_rejection_reasons``."""

    name: str
    kind: str
    column: str
    params: Dict[str, Any] = field(default_factory=dict, compare=False, hash=False)


@dataclass(frozen=True)
class Column:
    name: str
    type: str
    nullable: bool
    pattern: Optional[str] = None
    allowed_values: Optional[Tuple[str, ...]] = None
    minimum: Optional[float] = None
    exclusive_minimum: Optional[float] = None
    maximum: Optional[float] = None

    def rules(self) -> List[ColumnRule]:
        """Baseline rules, named by convention: ``invalid_<col>`` for patterns and allowed values,
        ``negative_<col>`` / ``non_positive_<col>`` for a lower bound of 0, ``<col>_out_of_range`` for other
        ranges, and ``missing_<col>`` for a non-nullable column without a value rule (value rules already
        reject NULL)."""
        rules: List[ColumnRule] = []
        if self.pattern is not None:
            rules.append(ColumnRule(f"invalid_{self.name}", PATTERN, self.name, {"pattern": self.pattern}))
        if self.allowed_values is not None:
            rules.append(
                ColumnRule(f"invalid_{self.name}", ALLOWED_VALUES, self.name, {"values": list(self.allowed_values)})
            )
        bounds = {
            key: value
            for key, value in (
                ("minimum", self.minimum),
                ("exclusive_minimum", self.exclusive_minimum),
                ("maximum", self.maximum),
            )
            if value is not None
        }
        if bounds:
            rules.append(ColumnRule(self._range_rule_name(bounds), RANGE, self.name, bounds))
        if not self.nullable and not rules:
            rules.append(ColumnRule(f"missing_{self.name}", NOT_NULL, self.name))
        return rules

    def _range_rule_name(self, bounds: Dict[str, float]) -> str:
        if bounds == {"minimum": 0}:
            return f"negative_{self.name}"
        if bounds == {"exclusive_minimum": 0}:
            return f"non_positive_{self.name}"
        return f"{self.name}_out_of_range"


@dataclass(frozen=True)
class ForeignKey:
    column: str
    entity: str
    ref_column: str

    @property
    def rule_name(self) -> str:
        """Silver reference rule for this key, for example ``unknown_customer`` for ``customers``."""
        return f"unknown_{self.entity[:-1] if self.entity.endswith('s') else self.entity}"


@dataclass(frozen=True)
class Freshness:
    warn_after_hours: float
    fail_after_hours: float


@dataclass(frozen=True)
class Dataset:
    name: str
    kind: str
    version: str
    description: str
    owner: str
    freshness: Freshness
    columns: Tuple[Column, ...]
    key: Tuple[str, ...]
    unique_keys: Tuple[Tuple[str, ...], ...] = ()
    foreign_keys: Tuple[ForeignKey, ...] = ()
    file_path: Optional[str] = None

    @property
    def column_names(self) -> List[str]:
        return [column.name for column in self.columns]

    @property
    def schema(self) -> Dict[str, str]:
        """Column name -> Spark type string (``decimal(12,2)``), as the schema check compares it."""
        return {column.name: column.type for column in self.columns}

    def column_rules(self) -> List[ColumnRule]:
        return [rule for column in self.columns for rule in column.rules()]


@dataclass(frozen=True)
class Contract:
    format_version: int
    entities: Dict[str, Dataset]
    data_products: Dict[str, Dataset]

    def dataset(self, name: str) -> Dataset:
        if name in self.entities:
            return self.entities[name]
        if name in self.data_products:
            return self.data_products[name]
        raise KeyError(f"{name} is not declared in metadata/datasets.yaml")


def _column(raw: Dict[str, Any]) -> Column:
    allowed = raw.get("allowed_values")
    return Column(
        name=raw["name"],
        type=str(raw["type"]),
        nullable=bool(raw["nullable"]),
        pattern=raw.get("pattern"),
        allowed_values=tuple(allowed) if allowed is not None else None,
        minimum=raw.get("minimum"),
        exclusive_minimum=raw.get("exclusive_minimum"),
        maximum=raw.get("maximum"),
    )


def _foreign_key(text: str) -> ForeignKey:
    column, reference = (part.strip() for part in text.split("->"))
    entity, ref_column = reference.split(".")
    return ForeignKey(column, entity, ref_column)


def _dataset(name: str, kind: str, raw: Dict[str, Any], document: Dict[str, Any]) -> Dataset:
    freshness = {**document.get("defaults", {}).get("freshness", {}), **raw.get("freshness", {})}
    key = raw.get("grain") if kind == DATA_PRODUCT else [raw["primary_key"]]
    return Dataset(
        name=name,
        kind=kind,
        version=str(raw["version"]),
        description=raw["description"].strip(),
        owner=raw.get("owner", document["owner"]),
        freshness=Freshness(float(freshness["warn_after_hours"]), float(freshness["fail_after_hours"])),
        columns=tuple(_column(column) for column in raw["columns"]),
        key=tuple(key),
        unique_keys=tuple(tuple(unique) for unique in raw.get("unique_keys", [])),
        foreign_keys=tuple(_foreign_key(text) for text in raw.get("foreign_keys", [])),
        file_path=raw.get("file_path"),
    )


def parse_contract(document: Dict[str, Any]) -> Contract:
    return Contract(
        format_version=int(document["format_version"]),
        entities={name: _dataset(name, ENTITY, raw, document) for name, raw in document["entities"].items()},
        data_products={
            name: _dataset(name, DATA_PRODUCT, raw, document)
            for name, raw in document.get("data_products", {}).items()
        },
    )


def parse_contract_text(text: str) -> Contract:
    return parse_contract(yaml.safe_load(text))


@lru_cache(maxsize=None)
def load_contract(path: Path = CONTRACT_PATH) -> Contract:
    return parse_contract_text(Path(path).read_text(encoding="utf-8"))


# --- Contract change classification (scripts/check_contract.py) -------------------------------------------

BREAKING = "breaking"
ADDITIVE = "additive"


@dataclass(frozen=True)
class Change:
    dataset: str
    severity: str
    description: str


def _version(text: str) -> Tuple[int, int, int]:
    match = _VERSION.match(text)
    if not match:
        raise ValueError(f"Invalid version '{text}': expected MAJOR.MINOR.PATCH")
    return tuple(int(part) for part in match.groups())  # type: ignore[return-value]


def dataset_changes(old: Dataset, new: Dataset) -> List[Change]:
    """Schema-level changes between two versions of a dataset.

    Breaking: a removed column, a changed type or nullability, a changed key or grain. Consumers that read
    the table (Gold jobs, agents, other engines) can fail on these.
    Additive: a new column. Existing readers keep working.
    Descriptions, owners, freshness, and value constraints do not change the table schema.
    """
    changes: List[Change] = []
    old_columns = {column.name: column for column in old.columns}
    new_columns = {column.name: column for column in new.columns}
    for name, column in old_columns.items():
        if name not in new_columns:
            changes.append(Change(new.name, BREAKING, f"column '{name}' removed"))
            continue
        replacement = new_columns[name]
        if replacement.type != column.type:
            changes.append(Change(new.name, BREAKING, f"column '{name}' type {column.type} -> {replacement.type}"))
        if replacement.nullable != column.nullable:
            changes.append(
                Change(new.name, BREAKING, f"column '{name}' nullable {column.nullable} -> {replacement.nullable}")
            )
    for name in new_columns.keys() - old_columns.keys():
        changes.append(Change(new.name, ADDITIVE, f"column '{name}' added"))
    if old.key != new.key:
        changes.append(Change(new.name, BREAKING, f"key {list(old.key)} -> {list(new.key)}"))
    return changes


def version_violations(old: Contract, new: Contract) -> List[str]:
    """Contract changes whose version bump is missing or too small. Empty means the change is acceptable."""
    violations: List[str] = []
    for section in ("entities", "data_products"):
        old_datasets: Dict[str, Dataset] = getattr(old, section)
        new_datasets: Dict[str, Dataset] = getattr(new, section)
        for name in old_datasets.keys() - new_datasets.keys():
            violations.append(f"{name}: removed from {section}; removing a dataset needs an ADR and a migration")
        for name, dataset in new_datasets.items():
            _version(dataset.version)
            if name not in old_datasets:
                continue
            previous = old_datasets[name]
            changes = dataset_changes(previous, dataset)
            old_version, new_version = _version(previous.version), _version(dataset.version)
            details = "; ".join(change.description for change in changes)
            if any(change.severity == BREAKING for change in changes) and new_version[0] <= old_version[0]:
                violations.append(
                    f"{name}: breaking change ({details}) needs a major version bump "
                    f"(was {previous.version}, now {dataset.version})"
                )
            elif changes and new_version[:2] <= old_version[:2]:
                violations.append(
                    f"{name}: additive change ({details}) needs at least a minor version bump "
                    f"(was {previous.version}, now {dataset.version})"
                )
            elif new_version < old_version:
                violations.append(f"{name}: version went backwards ({previous.version} -> {dataset.version})")
    return violations
