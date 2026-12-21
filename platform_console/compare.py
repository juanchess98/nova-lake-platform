"""The comparison page (Module 12, feature 2): ``compare_data`` between two sides, every table, then one in detail.

A side is an environment, a branch, ``<branch>@<hash>``, or ``<branch>~<n>`` (n commits back). The page opens from a
feature ("What changes in the data"), from a table's history ("before the latest publish"), and its summary shows
on the confirmation of a promotion. It informs and never blocks: a change of the data may be the purpose.
"""

import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

# What a side may be: an environment or branch name, optionally @<hash> or ~<n>. Anything else is refused before
# a read tool is called.
SIDE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,100}(@[0-9a-f]{8,64}|~[0-9]{1,3})?$")
TABLE = re.compile(r"^(gold|model|silver)\.[a-z_]{1,60}$")


@dataclass
class Request:
    base: str
    other: str
    table: str
    error: str = ""


def parse(params: Dict[str, str], default_other: str) -> Request:
    base = (params.get("base") or "main").strip()
    other = (params.get("other") or default_other).strip()
    table = (params.get("table") or "").strip()
    for value in (base, other):
        if not SIDE.match(value):
            return Request(base, other, table, f"{value!r} is not an environment, a branch, branch@hash, or branch~n.")
    if table and not TABLE.match(table):
        return Request(base, other, "", f"{table!r} is not a table such as gold.daily_revenue.")
    return Request(base, other, table)


@dataclass
class Row:
    table: str
    same: bool
    missing: str
    rows_base: Optional[int]
    rows_other: Optional[int]
    added: int
    removed: int
    changed: int
    columns: List[str]

    @property
    def state(self) -> str:
        return "ok" if self.same else "warning"


def rows(found: Dict[str, Any]) -> List[Row]:
    result = []
    for table in found.get("tables", []):
        exists = table.get("exists", {})
        missing = "" if all(exists.values()) else ("base" if not exists.get("base") else "other")
        counts = table.get("rows", {})
        columns = [f"+{c}" for c in table.get("columns_added", [])] + [f"-{c}" for c in table.get("columns_removed", [])]
        columns += [f"{c['column']} retyped" for c in table.get("columns_retyped", [])]
        result.append(Row(table["table"], table["same"], missing, counts.get("base"), counts.get("other"),
                          table.get("rows_added", 0), table.get("rows_removed", 0), table.get("rows_changed", 0), columns))
    return result


def summary(found: Dict[str, Any]) -> str:
    """One sentence for a promotion's confirmation page."""
    different = found.get("different", [])
    if not different:
        return f"The data of every Gold and model table is the same in {found['other']['name']} and {found['base']['name']}."
    names = ", ".join(different[:5]) + (f", and {len(different) - 5} more" if len(different) > 5 else "")
    return f"{len(different)} of {len(found.get('tables', []))} tables differ: {names}."
