"""Data comparison (Module 12, feature 2): what a change does to the data, table by table.

One DuckDB connection attaches both sides, read-only, as ``base`` and ``other`` (``core.duck.connect_refs``).
Rows are matched by the contract's key. Technical columns (names starting with ``_``) are left out. The SQL is plain
DuckDB, so the tests run it on local tables with the same names.
"""

from decimal import Decimal
from typing import Any, Dict, List, Optional, Sequence

BASE, OTHER = "base", "other"
SAMPLE_ROWS = 10
NUMERIC_TYPES = ("DECIMAL", "INTEGER", "BIGINT", "HUGEINT", "SMALLINT", "TINYINT", "DOUBLE", "FLOAT", "REAL")


def _quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _value(value: Any) -> Any:
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, (int, float, str, bool)) or value is None:
        return value
    return str(value)


def _columns(connection: Any, alias: str, layer: str, table: str) -> Optional[Dict[str, str]]:
    """``{column: type}`` without technical columns, or None when the table does not exist on that side."""
    try:
        rows = connection.execute(f"DESCRIBE {alias}.{_quote(layer)}.{_quote(table)}").fetchall()
    except Exception as error:  # noqa: BLE001 - DuckDB raises CatalogException (or an Iceberg error) when missing
        if "does not exist" in str(error) or "not found" in str(error).lower() or "Catalog" in type(error).__name__:
            return None
        raise
    return {row[0]: str(row[1]) for row in rows if not str(row[0]).startswith("_")}


def _numeric(column_type: str) -> bool:
    return column_type.upper().startswith(NUMERIC_TYPES)


def compare_table(connection: Any, layer: str, table: str, key: Sequence[str], sample: int = SAMPLE_ROWS) -> Dict[str, Any]:
    """Compare ``base.<layer>.<table>`` with ``other.<layer>.<table>``.

    Returns whether both exist, the columns added, removed, and retyped, the row counts, the rows added, removed,
    and changed (by ``key``), how many rows changed in each column, the totals of numeric columns on both sides,
    a sample of changed rows (the key, then old and new values of the columns that differ), and ``same``.
    """
    name = f"{layer}.{table}"
    base_columns = _columns(connection, BASE, layer, table)
    other_columns = _columns(connection, OTHER, layer, table)
    result: Dict[str, Any] = {"table": name, "exists": {BASE: base_columns is not None, OTHER: other_columns is not None}}
    if base_columns is None or other_columns is None:
        result["same"] = base_columns is None and other_columns is None
        return result

    result["columns_added"] = [c for c in other_columns if c not in base_columns]
    result["columns_removed"] = [c for c in base_columns if c not in other_columns]
    result["columns_retyped"] = [{"column": c, BASE: base_columns[c], OTHER: other_columns[c]}
                                 for c in base_columns if c in other_columns and base_columns[c] != other_columns[c]]
    common = [c for c in base_columns if c in other_columns]
    keys = [k for k in key if k in common] or common
    values = [c for c in common if c not in keys]
    b, o = f"{BASE}.{_quote(layer)}.{_quote(table)}", f"{OTHER}.{_quote(layer)}.{_quote(table)}"
    on = " AND ".join(f"b.{_quote(k)} IS NOT DISTINCT FROM o.{_quote(k)}" for k in keys)
    differs = [f"b.{_quote(c)} IS DISTINCT FROM o.{_quote(c)}" for c in values]

    counts = connection.execute(
        f"SELECT (SELECT count(*) FROM {b}), (SELECT count(*) FROM {o}), "
        f"(SELECT count(*) FROM {o} o ANTI JOIN {b} b ON {on}), "
        f"(SELECT count(*) FROM {b} b ANTI JOIN {o} o ON {on})"
    ).fetchone()
    result["rows"] = {BASE: counts[0], OTHER: counts[1]}
    result["rows_added"], result["rows_removed"] = counts[2], counts[3]

    changed_by_column: Dict[str, int] = {}
    sample_rows: List[Dict[str, Any]] = []
    changed = 0
    if differs:
        per_column = ", ".join(f"count(*) FILTER (WHERE {condition})" for condition in differs)
        row = connection.execute(
            f"SELECT count(*) FILTER (WHERE {' OR '.join(differs)}), {per_column} FROM {b} b JOIN {o} o ON {on}"
        ).fetchone()
        changed = row[0]
        changed_by_column = {column: count for column, count in zip(values, row[1:]) if count}
        if changed and sample:
            selected = ", ".join([*(f"b.{_quote(k)}" for k in keys),
                                  *(f"b.{_quote(c)}, o.{_quote(c)}" for c in values)])
            order = ", ".join(f"b.{_quote(k)}" for k in keys)
            for found in connection.execute(
                f"SELECT {selected} FROM {b} b JOIN {o} o ON {on} WHERE {' OR '.join(differs)} "
                f"ORDER BY {order} LIMIT {int(sample)}"
            ).fetchall():
                entry: Dict[str, Any] = {"key": {k: _value(v) for k, v in zip(keys, found[:len(keys)])}, "changes": {}}
                pairs = found[len(keys):]
                for index, column in enumerate(values):
                    old, new = pairs[2 * index], pairs[2 * index + 1]
                    if old != new:
                        entry["changes"][column] = {BASE: _value(old), OTHER: _value(new)}
                sample_rows.append(entry)
    result["rows_changed"] = changed
    result["changed_by_column"] = changed_by_column
    result["changed_sample"] = sample_rows

    numeric = [c for c in values if _numeric(base_columns[c]) and _numeric(other_columns[c])]
    totals: Dict[str, Dict[str, Any]] = {}
    if numeric:
        sums = ", ".join(f"(SELECT sum({_quote(c)}) FROM {side})" for c in numeric for side in (b, o))
        row = connection.execute(f"SELECT {sums}").fetchone()
        for index, column in enumerate(numeric):
            old, new = row[2 * index], row[2 * index + 1]
            difference = None
            if old is not None or new is not None:
                # Decimal on both sides, even when a column changed from DECIMAL to DOUBLE.
                difference = Decimal(str(new or 0)) - Decimal(str(old or 0))
                if difference == 0:
                    difference = Decimal(0)  # 0, not 0E-13 from two equal floats
            totals[column] = {BASE: _value(old), OTHER: _value(new), "difference": _value(difference)}
    result["totals"] = totals
    result["same"] = not (result["columns_added"] or result["columns_removed"] or result["columns_retyped"]
                          or result["rows_added"] or result["rows_removed"] or changed)
    return result


def feed_difference(base: Dict[str, Optional[Dict[int, int]]], other: Dict[str, Optional[Dict[int, int]]]) -> List[Dict[str, Any]]:
    """The entities whose Bronze tables consumed different change events on the two sides: ``{entity: offsets}``
    per side (None for a table loaded from files, or missing)."""
    differences = []
    for entity in sorted(set(base) | set(other)):
        if base.get(entity) != other.get(entity):
            differences.append({"entity": entity, BASE: base.get(entity), OTHER: other.get(entity)})
    return differences
