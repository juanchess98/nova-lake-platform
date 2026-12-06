"""The NovaLake data contract (``metadata/datasets.yaml``) as typed objects (ADR-014).

The contract drives the pipeline instead of only documenting it:

- Bronze ingestion reads each entity's ``file_path`` and checks its columns;
- Silver baseline quality rules are generated from column constraints (``Column.rules``);
- Silver, Gold, and dimensional model tables are checked against the contract schema after every write;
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
MODEL_TABLE = "model_table"

# Dimensional model roles (ADR-022). A table "built_from" GENERATED has no source entity (dim_date).
FACT = "fact"
DIMENSION = "dimension"
ROLES = (FACT, DIMENSION)
GENERATED = "generated"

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
    role: Optional[str] = None
    built_from: Optional[str] = None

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
    model: Dict[str, Dataset] = field(default_factory=dict)

    def dataset(self, name: str) -> Dataset:
        for section in (self.entities, self.data_products, self.model):
            if name in section:
                return section[name]
        raise KeyError(f"{name} is not declared in metadata/datasets.yaml")

    def model_table_built_from(self, entity: str) -> Optional[Dataset]:
        """The model table that keeps one row per ``entity`` row, if any."""
        return next((table for table in self.model.values() if table.built_from == entity), None)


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
    key = [raw["primary_key"]] if kind == ENTITY else raw.get("grain")
    # Model relationships ("column -> table.column") parse like entity foreign keys; ForeignKey.entity is the table.
    references = raw.get("relationships", []) if kind == MODEL_TABLE else raw.get("foreign_keys", [])
    if kind == MODEL_TABLE and raw.get("role") not in ROLES:
        raise ValueError(f"model table {name}: role must be one of {', '.join(ROLES)}")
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
        foreign_keys=tuple(_foreign_key(text) for text in references),
        file_path=raw.get("file_path"),
        role=raw.get("role"),
        built_from=raw.get("built_from"),
    )


def parse_contract(document: Dict[str, Any]) -> Contract:
    return Contract(
        format_version=int(document["format_version"]),
        entities={name: _dataset(name, ENTITY, raw, document) for name, raw in document["entities"].items()},
        data_products={
            name: _dataset(name, DATA_PRODUCT, raw, document)
            for name, raw in document.get("data_products", {}).items()
        },
        model={name: _dataset(name, MODEL_TABLE, raw, document) for name, raw in (document.get("model") or {}).items()},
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
    """Schema and constraint changes between two versions of a dataset.

    Breaking: a removed column, a changed type or nullability, a changed key or grain. Consumers that read
    the table (Gold jobs, agents, other engines) can fail on these. A tightened constraint (ADR-021) is
    breaking too: rows that passed before now go to quarantine, so the table and every KPI built on it change.
    Additive: a new column, or a relaxed constraint. Existing readers keep working.
    Descriptions, owners, and freshness change neither the schema nor which rows pass.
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
        changes.extend(Change(new.name, severity, text) for severity, text in constraint_changes(column, replacement))
    for name in new_columns.keys() - old_columns.keys():
        changes.append(Change(new.name, ADDITIVE, f"column '{name}' added"))
    if old.key != new.key:
        changes.append(Change(new.name, BREAKING, f"key {list(old.key)} -> {list(new.key)}"))
    if old.role != new.role or old.built_from != new.built_from:
        changes.append(Change(new.name, BREAKING, f"role or source {old.role}/{old.built_from} -> {new.role}/{new.built_from}"))
    old_keys, new_keys = set(old.foreign_keys), set(new.foreign_keys)
    for key in sorted(new_keys - old_keys, key=str):
        changes.append(Change(new.name, BREAKING, f"foreign key {key.column} -> {key.entity}.{key.ref_column} added"))
    for key in sorted(old_keys - new_keys, key=str):
        changes.append(Change(new.name, ADDITIVE, f"foreign key {key.column} -> {key.entity}.{key.ref_column} removed"))
    return changes


def constraint_changes(old: Column, new: Column) -> List[Tuple[str, str]]:
    """(severity, description) for each value constraint of a column that changed (ADR-021).

    Tightening (a new pattern or allowed-values list, fewer allowed values, a higher minimum, a lower maximum)
    is breaking; relaxing (the reverse) is additive. A changed pattern is breaking: whether it accepts fewer
    values cannot be decided, so it is treated as tightening.
    """
    name = old.name
    changes: List[Tuple[str, str]] = []
    if old.pattern != new.pattern:
        if new.pattern is None:
            changes.append((ADDITIVE, f"column '{name}' pattern removed"))
        else:
            changes.append((BREAKING, f"column '{name}' pattern {old.pattern!r} -> {new.pattern!r}"))
    if old.allowed_values != new.allowed_values:
        before = set(old.allowed_values) if old.allowed_values is not None else None
        after = set(new.allowed_values) if new.allowed_values is not None else None
        if after is None:
            changes.append((ADDITIVE, f"column '{name}' allowed values removed"))
        elif before is None:
            changes.append((BREAKING, f"column '{name}' allowed values {sorted(after)} added"))
        elif before - after:
            changes.append((BREAKING, f"column '{name}' no longer allows {sorted(before - after)}"))
        elif after - before:
            changes.append((ADDITIVE, f"column '{name}' now allows {sorted(after - before)}"))
    for bound, raises_tighten in (("minimum", True), ("exclusive_minimum", True), ("maximum", False)):
        before, after = getattr(old, bound), getattr(new, bound)
        if before == after:
            continue
        if after is None:
            changes.append((ADDITIVE, f"column '{name}' {bound} {before} removed"))
            continue
        tighter = before is None or (after > before if raises_tighten else after < before)
        changes.append((BREAKING if tighter else ADDITIVE, f"column '{name}' {bound} {before} -> {after}"))
    return changes


def version_violations(old: Contract, new: Contract) -> List[str]:
    """Contract changes whose version bump is missing or too small. Empty means the change is acceptable."""
    violations: List[str] = []
    for section in ("entities", "data_products", "model"):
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


# --- Pinned product meaning (ADR-021) ----------------------------------------------------------------------

DEFINITIONS_DIR = PROJECT_ROOT / "metadata" / "definitions"

# {product or model table: {case name: {"inputs": {entity: [rows]}, "expected": [rows]}}}
Definitions = Dict[str, Dict[str, Dict[str, Any]]]


def parse_definition(document: Dict[str, Any]) -> Tuple[str, Dict[str, Dict[str, Any]]]:
    """(product, cases) from one definition file. Only inputs and expected rows are kept: they are the meaning;
    descriptions can be reworded freely. Values become text and rows are sorted, so the YAML layout and row
    order do not count as a change."""

    def rows(items: List[Dict[str, Any]]) -> List[Dict[str, Optional[str]]]:
        normalized = [{key: None if value is None else str(value) for key, value in row.items()} for row in items]
        return sorted(normalized, key=lambda row: sorted(row.items(), key=lambda item: (item[0], item[1] or "")))

    cases = {
        name: {
            "inputs": {entity: rows(items) for entity, items in case.get("inputs", {}).items()},
            "expected": rows(case["expected"]),
        }
        for name, case in document["cases"].items()
    }
    return document["product"], cases


def load_definitions(directory: Path = DEFINITIONS_DIR) -> Definitions:
    return parse_definition_texts(path.read_text(encoding="utf-8") for path in sorted(Path(directory).glob("*.yaml")))


def parse_definition_texts(texts: Any) -> Definitions:
    return dict(parse_definition(yaml.safe_load(text)) for text in texts)


def definition_violations(
    old_contract: Contract, new_contract: Contract, old: Definitions, new: Definitions
) -> List[str]:
    """Products and model tables whose pinned meaning changed without a major version bump.

    A case whose inputs or expected rows changed, or that was removed, means the product computes something
    else for the same data. Consumers read the KPI by name, so that is breaking even with the same schema.
    Added cases, and products without a definition before, need no bump. Model tables (ADR-022) follow the
    same rule: measures in the semantic layer are computed from them.
    """
    violations: List[str] = []
    for product, cases in old.items():
        section = "data_products" if product in old_contract.data_products else "model"
        old_section, new_section = getattr(old_contract, section), getattr(new_contract, section)
        if product not in old_section or product not in new_section:
            continue
        current = new.get(product, {})
        changed = sorted(name for name, case in cases.items() if current.get(name) != case)
        if not changed:
            continue
        previous, dataset = old_section[product], new_section[product]
        if _version(dataset.version)[0] <= _version(previous.version)[0]:
            violations.append(
                f"{product}: pinned meaning changed (cases {', '.join(changed)} changed or removed in "
                f"metadata/definitions) needs a major version bump (was {previous.version}, now {dataset.version})"
            )
    return violations
