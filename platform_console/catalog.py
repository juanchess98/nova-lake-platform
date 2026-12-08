"""The catalog and the data asset pages' facts, as plain data (Module 11 phase 2, ADR-023).

The catalog lists every table the contract promises, by layer, with what the last pipeline run did to it. A data
asset page (``/datasets/<layer>.<table>``) shows one table: its contract, its job, its latest checks, what it reads
and feeds, and what it holds on ``main``. Everything comes from the read tier; the functions here only shape it,
so tests feed them canned tool answers.

Table names are checked against the contract before any query: SQL here is fixed text over contract names only.
"""

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from core.config import DEFAULT_BRANCH
from platform_console import home, links

# Layers in the order data flows. Quarantine sits after Silver: it holds the rows Silver rejected.
LAYERS = (
    ("bronze", "Bronze", "Sources as loaded, every column as text"),
    ("silver", "Silver", "Validated entities, typed as the contract says"),
    ("quarantine", "Quarantine", "Rows Silver rejected, with the rules they failed"),
    ("gold", "Gold", "Data products"),
    ("model", "Model", "Facts and dimensions for the semantic layer"),
)
LAYER_NAMES = {key: name for key, name, _role in LAYERS}
ENTITY_LAYERS = ("bronze", "silver", "quarantine")

SAMPLE_ROWS = 10
CELL_CHARS = 80
CHECK_RUNS = 5  # pipeline runs searched for the latest checks of a table


class UnknownTable(LookupError):
    """The table is not in the contract."""


def normalize(table: str) -> str:
    """``novalake.silver.orders`` or ``silver.orders`` -> ``silver.orders``."""
    return table.strip().removeprefix("novalake.")


# --- Catalog ------------------------------------------------------------------------------------


@dataclass
class Entry:
    table: str
    layer: str
    dataset: str
    kind: str
    version: str
    owner: str
    description: str
    state: str = "idle"  # ok, warning, failed, idle (not written by the last run)
    row_count: Optional[int] = None

    @property
    def url(self) -> str:
        return f"/datasets/{self.table}"


def table_index(datasets: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """Every contract table -> its dataset (``list_datasets``)."""
    return {table: dataset for dataset in datasets["datasets"] for table in dataset["tables"]}


def entries(datasets: Dict[str, Any], run: Optional[Dict[str, Any]]) -> List[Entry]:
    """One entry per table, in layer order, with the state the last pipeline run left it in."""
    failed, warned, rows = set(), set(), {}
    if run:
        failed = {check["asset"].replace("/", ".") for check in run.get("failed_checks", [])}
        warned = {check["asset"].replace("/", ".") for check in run.get("warning_checks", [])}
        rows = {
            item["asset"].replace("/", "."): item.get("metadata", {}).get("row_count")
            for item in run.get("materializations", [])
        }
    result = []
    for table, dataset in table_index(datasets).items():
        layer = table.split(".")[0]
        entry = Entry(
            table, layer, dataset["name"], dataset["kind"], dataset["version"], dataset["owner"],
            dataset.get("description") or "",
        )
        if table in failed:
            entry.state = "failed"
        elif table in warned:
            entry.state = "warning"
        elif table in rows:
            entry.state = "ok"
        entry.row_count = rows.get(table)
        result.append(entry)
    order = {key: index for index, (key, _name, _role) in enumerate(LAYERS)}
    return sorted(result, key=lambda e: (order.get(e.layer, len(order)), e.table))


def filter_entries(items: List[Entry], query: str = "", layer: str = "") -> List[Entry]:
    needle = query.strip().lower()
    return [
        entry
        for entry in items
        if (not layer or entry.layer == layer)
        and (not needle or any(needle in text.lower() for text in (entry.table, entry.dataset, entry.description, entry.owner)))
    ]


def by_layer(items: List[Entry]) -> List[Tuple[str, str, str, List[Entry]]]:
    """(key, name, role, entries) for every layer that has entries, in flow order."""
    return [
        (key, name, role, [entry for entry in items if entry.layer == key])
        for key, name, role in LAYERS
        if any(entry.layer == key for entry in items)
    ]


# --- Data asset page ----------------------------------------------------------------------------


@dataclass
class Asset:
    table: str
    layer: str
    dataset: Dict[str, Any]  # describe_dataset
    detail: Dict[str, Any]  # the table's entry in describe_dataset["tables"]: job, script, reads, checks

    @property
    def name(self) -> str:
        return self.table.split(".", 1)[1]

    @property
    def is_entity(self) -> bool:
        return self.dataset["kind"] == "entity"

    @property
    def keys(self) -> List[str]:
        return self.dataset.get("key") or self.dataset.get("grain") or []

    @property
    def key_label(self) -> str:
        return "Key" if "key" in self.dataset else "Grain"

    @property
    def quarantine_table(self) -> Optional[str]:
        """Where this table's rejected rows go (Silver and quarantine tables of an entity)."""
        if self.is_entity and self.layer in ("silver", "quarantine"):
            return f"quarantine.{self.dataset['name']}"
        return None

    def reference_table(self, references: str) -> Optional[str]:
        """The table a foreign key points to, in this table's layer (``customers.customer_id`` -> silver)."""
        entity = references.split(".", 1)[0]
        if self.layer == "model":
            return f"model.{entity}"
        if self.layer in ENTITY_LAYERS:
            return f"{'silver' if self.layer == 'quarantine' else self.layer}.{entity}"
        return None


def resolve(read: Any, table: str) -> Asset:
    """The asset page's contract facts for a table, or ``UnknownTable``."""
    table = normalize(table)
    index = table_index(read.list_datasets())
    if table not in index:
        raise UnknownTable(table)
    dataset = read.describe_dataset(index[table]["name"])
    detail = next((item for item in dataset["tables"] if item["table"] == table), {"checks": [], "reads": []})
    return Asset(table, table.split(".")[0], dataset, detail)


@dataclass
class CheckRow:
    name: str
    severity: str
    description: str
    state: str  # passed, failed, warning, not_evaluated
    facts: List[Tuple[str, Any]] = field(default_factory=list)


@dataclass
class Checks:
    run_id: Optional[str]
    run_status: Optional[str]
    rows: List[CheckRow]

    @property
    def failed(self) -> List[CheckRow]:
        return [row for row in self.rows if row.state in ("failed", "warning")]

    @property
    def run_url(self) -> Optional[str]:
        return links.dagster_run(self.run_id) if self.run_id else None


def _facts(metadata: Dict[str, Any]) -> List[Tuple[str, Any]]:
    """Check metadata worth reading on the page: scalars and non-empty lists or maps, in order."""
    facts = []
    for key, value in (metadata or {}).items():
        if value in (None, "", [], {}):
            continue
        facts.append((key.replace("_", " "), value))
    return facts[:6]


def latest_checks(read: Any, asset: Asset, env: str = DEFAULT_BRANCH) -> Checks:
    """The checks of the newest pipeline run that evaluated this table, merged with the declared checks.

    Evaluation runs (``novalake_eval``) never publish, so their results are not what ``main`` holds: only
    ``novalake_pipeline`` runs of the environment count here."""
    found: Dict[str, Any] = {"checks": []}
    for run in read.list_runs(limit=CHECK_RUNS, job=home.PIPELINE_JOB, env=env)["runs"]:
        found = read.get_asset_checks(asset.table, run["run_id"])
        if found.get("checks"):
            break
    results = {check["check"]: check for check in found.get("checks", [])}
    rows = []
    for declared in asset.detail.get("checks", []):
        result = results.pop(declared["name"], None)
        rows.append(_check_row(declared["name"], declared["severity"], declared.get("description", ""), result))
    for name, result in results.items():  # evaluated but not declared (a workspace registry's new check)
        rows.append(_check_row(name, result.get("severity", "ERROR"), "", result))
    evaluated = bool(found.get("checks"))
    return Checks(found.get("run_id") if evaluated else None, found.get("run_status") if evaluated else None, rows)


def _check_row(name: str, severity: str, description: str, result: Optional[Dict[str, Any]]) -> CheckRow:
    if result is None:
        state = "not_evaluated"
    elif result["passed"]:
        state = "passed"
    else:
        state = "failed" if severity == "ERROR" else "warning"
    return CheckRow(name, severity, description, state, _facts(result.get("metadata", {})) if result else [])


@dataclass
class OnMain:
    quality: List[Dict[str, Any]]
    row_count: Optional[int]
    written_at: Optional[datetime]
    written_ago: Optional[str]
    freshness: str  # ok, warning, failed, idle (never written)
    storage_url: Optional[str]
    sample_columns: List[str]
    sample_rows: List[List[str]]

    @property
    def quality_failed(self) -> List[Dict[str, Any]]:
        return [check for check in self.quality if not check["passed"]]


def _cell(value: Any) -> str:
    text = "" if value is None else str(value)
    return text if len(text) <= CELL_CHARS else text[: CELL_CHARS - 1] + "…"


def _timestamp(value: Any) -> Optional[datetime]:
    if value is None:
        return None
    if isinstance(value, datetime):
        moment = value
    else:
        moment = datetime.fromisoformat(str(value))
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def table_location(manifest_list: str) -> str:
    """``s3://bucket/warehouse/silver/orders_<uuid>/metadata/snap-....avro`` -> the table's folder."""
    return manifest_list.split("/metadata/", 1)[0]


def on_main(read: Any, asset: Asset, now: Optional[datetime] = None, ref: str = DEFAULT_BRANCH) -> OnMain:
    """What the environment's branch (``main`` for production) holds for the table: the contract re-check, the
    last write, its folder, and a sample."""
    now = now or datetime.now(timezone.utc)
    identifier = f"novalake.{asset.table}"
    quality = read.run_quality_check(asset.table, ref=ref)["checks"]
    row_count = next((check.get("row_count") for check in quality if check["check"] == "not_empty"), None)
    if asset.layer == "quarantine":  # an empty quarantine is the good case; the rejections panel shows the rest
        quality = []

    snapshot = read.query(
        f"SELECT timestamp_ms, manifest_list FROM iceberg_snapshots('{identifier}') ORDER BY timestamp_ms DESC",
        ref=ref,
        limit=1,
    )["rows"]
    written_at = _timestamp(snapshot[0][0]) if snapshot else None
    storage_url = links.minio_location(table_location(snapshot[0][1])) if snapshot else None

    freshness, written_ago = "idle", None
    if written_at:
        hours = (now - written_at).total_seconds() / 3600
        written_ago = home.ago((now - written_at).total_seconds())
        limits = asset.dataset.get("freshness_hours") or {}
        if limits.get("fail_after") is not None and hours > limits["fail_after"]:
            freshness = "failed"
        elif limits.get("warn_after") is not None and hours > limits["warn_after"]:
            freshness = "warning"
        else:
            freshness = "ok"

    columns: List[str] = []
    rows: List[List[str]] = []
    if asset.layer != "quarantine":  # rejected rows show on the rejections panel, with their reasons
        sample = read.query(f"SELECT * FROM {identifier}", ref=ref, limit=SAMPLE_ROWS)
        columns = [column for column in sample["columns"] if column != "_raw_record"]
        keep = [index for index, column in enumerate(sample["columns"]) if column != "_raw_record"]
        rows = [[_cell(row[index]) for index in keep] for row in sample["rows"]]
    return OnMain(quality, row_count, written_at, written_ago, freshness, storage_url, columns, rows)


@dataclass
class Rejections:
    entity: str
    table: str
    total: int
    by_reason: List[Tuple[str, int]]
    samples: List[Dict[str, Any]]


def rejections(read: Any, asset: Asset, ref: str = DEFAULT_BRANCH) -> Optional[Rejections]:
    """Rows Silver rejected for the table's entity, on ``main`` or a kept run branch (Silver and quarantine pages)."""
    if not asset.quarantine_table:
        return None
    found = read.get_rejections(asset.dataset["name"], ref=ref)
    by_reason = sorted(found.get("rejections_by_reason", {}).items(), key=lambda item: (-item[1], item[0]))
    samples = [
        {"reasons": sample.get("reasons") or [], "raw_record": _cell(sample.get("raw_record"))}
        for sample in found.get("samples", [])
    ]
    return Rejections(asset.dataset["name"], asset.quarantine_table, found.get("rejected_rows", 0), by_reason, samples)


@dataclass
class Neighbors:
    upstream_tables: List[str]
    upstream_files: List[str]
    downstream_tables: List[str]
    # One job away (phase 6.4): what the table's job reads, and what the jobs that read it write.
    direct_upstream: List[str] = field(default_factory=list)
    direct_downstream: List[str] = field(default_factory=list)

    @property
    def further(self) -> int:
        """Tables and files beyond the direct neighbors, in both directions."""
        everything = len(self.upstream_tables) + len(self.upstream_files) + len(self.downstream_tables)
        return max(0, everything - len(self.direct_upstream) - len(self.direct_downstream))


def lineage(read: Any, asset: Asset, known: Optional[set] = None, env: str = DEFAULT_BRANCH) -> Neighbors:
    """Every table and raw file upstream, and every table downstream, from the OpenLineage events in Marquez.

    Only tables the contract knows get a page; others (an evaluation's scratch output) are left out."""
    found = read.get_lineage(asset.table, env=env)
    up = found.get("upstream", {}).get("datasets", [])
    down = found.get("downstream", {}).get("datasets", [])

    def tables(names: List[str]) -> List[str]:
        return [name for name in names if not name.endswith(".csv") and (known is None or name in known)]

    direct = found.get("direct") or {}
    direct_up = [name for name in direct.get("upstream", []) if name.endswith(".csv") or known is None or name in known]
    direct_down = tables(direct.get("downstream", []))
    return Neighbors(tables(up), [name for name in up if name.endswith(".csv")], tables(down), direct_up, direct_down)
