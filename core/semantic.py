"""The semantic layer (ADR-022, Module 10): the Cube data model as data, a Cube REST client, and the
reconciliation of the governed measures with the Gold data products.

``semantic/model/cubes/*.yml`` defines one cube per dimensional model table, its joins, and its measures.
``semantic/reconciliation.yaml`` says which Cube query must reproduce which Gold product. After every publish,
the ``semantic/reconciliation`` Dagster asset runs ``reconcile`` on ``main``: a measure that drifts from its
product fails it.

This module has no Spark or Dagster dependency, so tests, the orchestrator, and agents can use it.
"""

import base64
import hashlib
import hmac
import json
import re
import time
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

import requests
import yaml

from core.config import CUBE_API_SECRET, CUBE_URL, PROJECT_ROOT

SEMANTIC_DIR = PROJECT_ROOT / "semantic"
CUBES_DIR = SEMANTIC_DIR / "model" / "cubes"
VIEWS_DIR = SEMANTIC_DIR / "model" / "views"
RECONCILIATION_PATH = SEMANTIC_DIR / "reconciliation.yaml"

MODEL_TABLE_PREFIX = "novalake.model."
TIME_GRANULARITY = "day"
# Cube's default maximum rows per query. A result this large may be truncated, so reconciliation refuses it.
ROW_LIMIT = 50000

_JOIN = re.compile(r"^\s*\{CUBE\}\.(\w+)\s*=\s*\{(\w+)\}\.(\w+)\s*$")


# --- The data model -------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Join:
    cube: str
    column: str
    ref_column: str


@dataclass(frozen=True)
class SemanticCube:
    name: str
    table: str  # the dimensional model table, for example fct_orders
    joins: Tuple[Join, ...]
    measures: Dict[str, Dict[str, Any]] = field(compare=False, hash=False)
    dimensions: Dict[str, Dict[str, Any]] = field(compare=False, hash=False)


def _join(cube: str, raw: Dict[str, Any]) -> Join:
    match = _JOIN.match(raw["sql"])
    if not match or match.group(2) != raw["name"]:
        raise ValueError(f"cube {cube}: join {raw['name']} must be '{{CUBE}}.<column> = {{{raw['name']}}}.<column>'")
    return Join(raw["name"], match.group(1), match.group(3))


def _cube(raw: Dict[str, Any]) -> SemanticCube:
    table = raw["sql_table"]
    if not table.startswith(MODEL_TABLE_PREFIX):
        raise ValueError(f"cube {raw['name']}: sql_table must be a dimensional model table ({MODEL_TABLE_PREFIX}<table>)")
    return SemanticCube(
        name=raw["name"],
        table=table[len(MODEL_TABLE_PREFIX):],
        joins=tuple(_join(raw["name"], join) for join in raw.get("joins", [])),
        measures={measure["name"]: measure for measure in raw.get("measures", [])},
        dimensions={dimension["name"]: dimension for dimension in raw.get("dimensions", [])},
    )


def parse_semantic_model(documents: Sequence[Dict[str, Any]]) -> Dict[str, SemanticCube]:
    cubes = [_cube(raw) for document in documents for raw in document.get("cubes", [])]
    names = [cube.name for cube in cubes]
    if len(names) != len(set(names)):
        raise ValueError(f"duplicate cube names: {sorted(names)}")
    return {cube.name: cube for cube in cubes}


@lru_cache(maxsize=None)
def load_semantic_model(directory: Path = CUBES_DIR) -> Dict[str, SemanticCube]:
    paths = sorted(Path(directory).glob("*.yml"))
    return parse_semantic_model([yaml.safe_load(path.read_text(encoding="utf-8")) for path in paths])


@dataclass(frozen=True)
class SemanticView:
    """A view of ``semantic/model/views``: one flat table of the SQL API for BI tools (``bi/dashboards``)."""

    name: str
    members: Dict[str, Tuple[str, str]] = field(compare=False, hash=False)  # view member -> (cube, member)

    def measures(self, model: Mapping[str, SemanticCube]) -> List[str]:
        return [name for name, (cube, member) in self.members.items() if member in model[cube].measures]


def _view(raw: Dict[str, Any], model: Mapping[str, SemanticCube]) -> SemanticView:
    members: Dict[str, Tuple[str, str]] = {}
    for part in raw["cubes"]:
        path = part["join_path"].split(".")
        if path[0] not in model:
            raise ValueError(f"view {raw['name']}: unknown cube {path[0]}")
        for source, target in zip(path, path[1:]):
            if target not in {join.cube for join in model[source].joins}:
                raise ValueError(f"view {raw['name']}: cube {source} has no join to {target}")
        cube = model[path[-1]]
        for member in part["includes"]:
            if member not in cube.measures and member not in cube.dimensions:
                raise ValueError(f"view {raw['name']}: {cube.name} has no member {member}")
            if member in members:
                raise ValueError(f"view {raw['name']}: member {member} is included twice")
            members[member] = (cube.name, member)
    return SemanticView(raw["name"], members)


def parse_views(documents: Sequence[Dict[str, Any]], model: Mapping[str, SemanticCube]) -> Dict[str, SemanticView]:
    views = [_view(raw, model) for document in documents for raw in document.get("views", [])]
    names = [view.name for view in views]
    if len(names) != len(set(names)) or set(names) & set(model):
        raise ValueError(f"view names must be unique and differ from cube names: {sorted(names)}")
    return {view.name: view for view in views}


def load_views(directory: Path = VIEWS_DIR) -> Dict[str, SemanticView]:
    paths = sorted(Path(directory).glob("*.yml"))
    return parse_views([yaml.safe_load(path.read_text(encoding="utf-8")) for path in paths], load_semantic_model())


def member_exists(model: Mapping[str, SemanticCube], member: str) -> bool:
    """``cube.measure``, ``cube.dimension``, or ``cube.time_dimension.day``."""
    parts = member.split(".")
    cube = model.get(parts[0])
    if cube is None or len(parts) not in (2, 3):
        return False
    if len(parts) == 3:
        return parts[2] == TIME_GRANULARITY and cube.dimensions.get(parts[1], {}).get("type") == "time"
    return parts[1] in cube.measures or parts[1] in cube.dimensions


MEASURE, DIMENSION, TIME = "measure", "dimension", "time"


def resolve_member(
    model: Mapping[str, SemanticCube], views: Mapping[str, SemanticView], member: str
) -> Optional[Tuple[str, str, str]]:
    """``cube.member`` or ``view.member`` -> (cube, member, kind), kind ``measure``, ``dimension``, or ``time``.

    A view member resolves to the cube member it exposes, so callers can tell which governed measure a view
    query uses. None for anything else (unknown names, time granularity suffixes, private members).
    """
    parts = member.split(".")
    if len(parts) != 2:
        return None
    source, name = parts
    if source in views:
        if name not in views[source].members:
            return None
        source, name = views[source].members[name]
    cube = model.get(source)
    if cube is None:
        return None
    if name in cube.measures:
        return source, name, MEASURE
    dimension = cube.dimensions.get(name)
    if dimension is None or (dimension.get("primary_key") and not dimension.get("public", False)):
        return None
    return source, name, TIME if dimension.get("type") == "time" else DIMENSION


def measure_aliases(views: Mapping[str, SemanticView], cube: str, measure: str) -> List[str]:
    """Every name a governed measure is queried by: ``cube.measure`` and each view member exposing it."""
    names = [f"{cube}.{measure}"]
    for view in views.values():
        names += [f"{view.name}.{name}" for name, target in view.members.items() if target == (cube, measure)]
    return names


# --- Reconciliation with Gold ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class ReconciliationCheck:
    product: str
    columns: Dict[str, str]  # Gold column -> Cube member
    keys: Tuple[str, ...]
    filters: Tuple[Dict[str, Any], ...] = ()
    tolerance: Dict[str, float] = field(default_factory=dict)
    gold_rows_only: bool = False

    @property
    def values(self) -> List[str]:
        return [column for column in self.columns if column not in self.keys]

    def cube_query(self) -> Dict[str, Any]:
        """The Cube REST query whose rows are the product's rows."""
        dimensions, time_dimensions = [], []
        for column in self.keys:
            member = self.columns[column]
            if member.endswith(f".{TIME_GRANULARITY}"):
                time_dimensions.append({"dimension": member.rsplit(".", 1)[0], "granularity": TIME_GRANULARITY})
            else:
                dimensions.append(member)
        query: Dict[str, Any] = {
            "measures": [self.columns[column] for column in self.values],
            "dimensions": dimensions,
            "timeDimensions": time_dimensions,
            "limit": ROW_LIMIT,
        }
        if self.filters:
            query["filters"] = [dict(item) for item in self.filters]
        return query


def parse_reconciliation(document: Dict[str, Any]) -> List[ReconciliationCheck]:
    return [
        ReconciliationCheck(
            product=raw["product"],
            columns=dict(raw["columns"]),
            keys=tuple(raw["keys"]),
            filters=tuple(raw.get("filters", [])),
            tolerance={column: float(value) for column, value in raw.get("tolerance", {}).items()},
            gold_rows_only=bool(raw.get("gold_rows_only", False)),
        )
        for raw in document["checks"]
    ]


def load_reconciliation(path: Path = RECONCILIATION_PATH) -> List[ReconciliationCheck]:
    return parse_reconciliation(yaml.safe_load(Path(path).read_text(encoding="utf-8")))


@dataclass(frozen=True)
class ReconciliationResult:
    product: str
    gold_rows: int
    cube_rows: int
    missing_in_cube: Tuple[str, ...]
    missing_in_gold: Tuple[str, ...]
    mismatches: Tuple[Dict[str, Any], ...]

    @property
    def passed(self) -> bool:
        return not (self.missing_in_cube or self.missing_in_gold or self.mismatches)

    def summary(self, sample: int = 5) -> Dict[str, Any]:
        return {
            "product": self.product,
            "passed": self.passed,
            "gold_rows": self.gold_rows,
            "cube_rows": self.cube_rows,
            "missing_in_cube": len(self.missing_in_cube),
            "missing_in_gold": len(self.missing_in_gold),
            "mismatches": len(self.mismatches),
            "sample": [*self.missing_in_cube[:sample], *self.missing_in_gold[:sample], *self.mismatches[:sample]],
        }


def _key_value(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    text = str(value)
    # Cube returns a daily time dimension as 2023-06-01T00:00:00.000.
    return text[:10] if re.match(r"^\d{4}-\d{2}-\d{2}T", text) else text


def _number(value: Any) -> Optional[Decimal]:
    if value is None:
        return None
    try:
        return Decimal(str(value))
    except InvalidOperation as error:
        raise ValueError(f"not a number: {value!r}") from error


def compare(
    check: ReconciliationCheck, gold_rows: Sequence[Mapping[str, Any]], cube_rows: Sequence[Mapping[str, Any]]
) -> ReconciliationResult:
    """Compare Gold rows with Cube rows (both keyed by Gold column names) on the product's grain."""

    def index(rows: Sequence[Mapping[str, Any]]) -> Dict[str, Mapping[str, Any]]:
        return {"|".join(_key_value(row[column]) for column in check.keys): row for row in rows}

    gold, cube = index(gold_rows), index(cube_rows)
    mismatches = []
    for key in sorted(gold.keys() & cube.keys()):
        for column in check.values:
            expected, actual = _number(gold[key][column]), _number(cube[key][column])
            if expected is None or actual is None:
                if expected != actual:
                    mismatches.append({"key": key, "column": column, "gold": str(expected), "cube": str(actual)})
                continue
            if abs(expected - actual) > Decimal(str(check.tolerance.get(column, 0))) + Decimal("1e-9"):
                mismatches.append({"key": key, "column": column, "gold": str(expected), "cube": str(actual)})
    return ReconciliationResult(
        product=check.product,
        gold_rows=len(gold),
        cube_rows=len(cube),
        missing_in_cube=tuple(sorted(gold.keys() - cube.keys())),
        missing_in_gold=() if check.gold_rows_only else tuple(sorted(cube.keys() - gold.keys())),
        mismatches=tuple(mismatches),
    )


def cube_rows_for(check: ReconciliationCheck, rows: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    """Rename Cube result members to Gold column names."""
    return [{column: row.get(member) for column, member in check.columns.items()} for row in rows]


def gold_query(check: ReconciliationCheck) -> str:
    return f"SELECT {', '.join(check.columns)} FROM novalake.gold.{check.product}"


# --- Cube REST client -----------------------------------------------------------------------------------------


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def api_token(
    secret: str = CUBE_API_SECRET, lifetime_seconds: int = 300, now: Optional[float] = None, ref: Optional[str] = None
) -> str:
    """An HS256 JWT for Cube's REST API, signed with its API secret. ``ref`` is the Nessie branch Cube reads
    (its security context, ADR-024); without it Cube reads ``main``."""
    issued = int(now if now is not None else time.time())
    claims: Dict[str, Any] = {"iat": issued, "exp": issued + lifetime_seconds}
    if ref:
        claims["ref"] = ref
    header = _b64(json.dumps({"alg": "HS256", "typ": "JWT"}, separators=(",", ":")).encode())
    payload = _b64(json.dumps(claims, separators=(",", ":")).encode())
    signature = hmac.new(secret.encode(), f"{header}.{payload}".encode(), hashlib.sha256).digest()
    return f"{header}.{payload}.{_b64(signature)}"


class CubeClient:
    """Cube REST API (``/cubejs-api/v1``). Cube answers ``Continue wait`` while a query runs; ``load`` waits."""

    def __init__(
        self,
        url: str = CUBE_URL,
        secret: str = CUBE_API_SECRET,
        timeout_seconds: float = 300,
        ref: Optional[str] = None,
    ):
        self.url = url.rstrip("/")
        self.secret = secret
        self.timeout_seconds = timeout_seconds
        self.ref = ref  # the environment's Nessie branch; None reads main

    def load(self, query: Dict[str, Any], strict: bool = True, ref: Optional[str] = None) -> List[Dict[str, Any]]:
        """Rows of a query. Each cube's refresh key is the max ``_processed_timestamp`` of its table, so Cube's
        cache follows the published state: a new publish changes the key and the next query reads main again.

        ``strict`` refuses a result that reaches the query's limit (it may be truncated); callers that ask for
        one row more than they need to detect truncation themselves pass ``strict=False``. ``ref`` reads another
        environment's branch than the client's own."""
        body = {"query": query}
        deadline = time.monotonic() + self.timeout_seconds
        while True:
            response = requests.post(
                f"{self.url}/cubejs-api/v1/load",
                json=body,
                headers={"Authorization": api_token(self.secret, ref=ref or self.ref)},
                timeout=self.timeout_seconds,
            )
            result = response.json()
            if result.get("error") == "Continue wait":
                if time.monotonic() > deadline:
                    raise TimeoutError(f"Cube did not answer within {self.timeout_seconds}s")
                time.sleep(1)
                continue
            if response.status_code != 200 or "error" in result:
                raise RuntimeError(f"Cube query failed ({response.status_code}): {result.get('error', result)}")
            rows = result["data"]
            if strict and len(rows) >= query.get("limit", ROW_LIMIT):
                raise RuntimeError(f"Cube returned {len(rows)} rows, the query limit: the result may be truncated")
            return rows


def reconcile(
    load_cube: Callable[[Dict[str, Any]], List[Dict[str, Any]]],
    query_gold: Callable[[str], List[Dict[str, Any]]],
    checks: Optional[Sequence[ReconciliationCheck]] = None,
) -> List[ReconciliationResult]:
    """Run every reconciliation check: Cube's answer against the Gold product, on the same catalog state."""
    results = []
    for check in checks if checks is not None else load_reconciliation():
        cube_rows = cube_rows_for(check, load_cube(check.cube_query()))
        results.append(compare(check, query_gold(gold_query(check)), cube_rows))
    return results


def reconcile_ref(ref: str, client: Optional[CubeClient] = None) -> List[ReconciliationResult]:
    """Reconcile Cube with the Gold products of one environment's branch (Gold read with DuckDB, read-only;
    Cube asked for the same ref)."""
    from core.duck import connect

    connection = connect(ref)

    def query_gold(sql: str) -> List[Dict[str, Any]]:
        cursor = connection.execute(sql)
        columns = [description[0] for description in cursor.description]
        return [dict(zip(columns, row)) for row in cursor.fetchall()]

    return reconcile((client or CubeClient(ref=ref)).load, query_gold)


def reconcile_main(client: Optional[CubeClient] = None) -> List[ReconciliationResult]:
    """Reconcile Cube with the Gold products published on ``main``."""
    from core.config import DEFAULT_BRANCH

    return reconcile_ref(DEFAULT_BRANCH, client)
