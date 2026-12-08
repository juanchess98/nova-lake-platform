"""The facts of the metrics pages (Module 11, phase 4): ``/metrics`` and ``/metrics/<cube>.<measure>``.

Measures come from ``list_metrics`` and values from ``query_metric`` (the read tier: governed measures, ``main``
only). Two definitions are read from the repository, as data, because no service owns them:

- ``bi/dashboards``: which Superset dashboard tiles use each measure. Datasets are Cube views, and a chart's
  metrics are view members, so a chart's metric ``revenue`` on the view ``sales`` is the measure behind
  ``sales.revenue`` (``also_in_views`` of ``list_metrics``);
- ``semantic/reconciliation.yaml``: which Gold product column each measure must reproduce.
"""

import json
from dataclasses import dataclass, field
from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple
from urllib.parse import urlencode

import yaml

from core import semantic
from core.config import PROJECT_ROOT
from platform_console import charts, links

BUNDLE_DIR = PROJECT_ROOT / "bi" / "dashboards"
QUERY_ROW_LIMIT = 100
DEFAULT_LIMIT = 25
# Chart params that name a saved metric (a view member). Ad hoc metrics (dicts) are refused by tests/test_bi_dashboards.
_CHART_METRIC_KEYS = ("metric", "metrics", "percent_metrics", "timeseries_limit_metric", "x_axis_sort")
# Superset's chart types, as a person reads them on the dashboard.
_CHART_KINDS = {
    "big_number_total": "number",
    "echarts_timeseries_line": "line",
    "echarts_timeseries_bar": "bars",
    "pie": "pie",
    "table": "table",
}


class UnknownMeasure(LookupError):
    """Not a governed measure of the semantic layer."""


class BadQuery(ValueError):
    """A query form value the measure does not accept. The message says which and what is allowed."""


# --- Dashboards that use a measure ----------------------------------------------------------------------------


@dataclass(frozen=True)
class Tile:
    name: str
    kind: str


@dataclass(frozen=True)
class DashboardUse:
    slug: str
    title: str
    tiles: Tuple[Tile, ...]

    @property
    def url(self) -> str:
        return links.superset_dashboard(self.slug)


def _load(directory: Path, kind: str) -> List[Dict[str, Any]]:
    return [yaml.safe_load(path.read_text(encoding="utf-8")) for path in sorted((directory / kind).rglob("*.yaml"))]


def _chart_metrics(params: Mapping[str, Any]) -> List[str]:
    names: List[str] = []
    for key in _CHART_METRIC_KEYS:
        value = params.get(key)
        for name in value if isinstance(value, list) else [value]:
            if isinstance(name, str) and name not in names:
                names.append(name)
    return names


def dashboard_uses(directory: Path = BUNDLE_DIR) -> Dict[str, List[DashboardUse]]:
    """View member (``sales.revenue``) -> the dashboards whose tiles use it, from the exported bundle.

    Parsed once per version of the bundle: a new export (``scripts/export_dashboards``) is read on the next page."""
    files = tuple((str(path), path.stat().st_mtime_ns) for path in sorted(Path(directory).rglob("*.yaml")))
    return _dashboard_uses(Path(directory), files)


@lru_cache(maxsize=4)
def _dashboard_uses(directory: Path, files: Tuple[Tuple[str, int], ...]) -> Dict[str, List[DashboardUse]]:
    datasets = {dataset["uuid"]: dataset for dataset in _load(directory, "datasets")}
    charts = {chart["uuid"]: chart for chart in _load(directory, "charts")}
    uses: Dict[str, List[DashboardUse]] = {}
    for dashboard in sorted(_load(directory, "dashboards"), key=lambda item: item["dashboard_title"]):
        tiles: Dict[str, List[Tile]] = {}
        for item in dashboard["position"].values():
            if not isinstance(item, dict) or item.get("type") != "CHART":
                continue
            chart = charts.get(item["meta"]["uuid"])
            dataset = datasets.get(chart["dataset_uuid"]) if chart else None
            if chart is None or dataset is None:
                continue
            saved = {metric["metric_name"] for metric in dataset.get("metrics") or []}
            tile = Tile(chart["slice_name"], _CHART_KINDS.get(chart["viz_type"], chart["viz_type"]))
            for name in _chart_metrics(chart["params"]):
                if name in saved:
                    tiles.setdefault(f"{dataset['table_name']}.{name}", []).append(tile)
        for member, member_tiles in tiles.items():
            uses.setdefault(member, []).append(
                DashboardUse(dashboard["slug"], dashboard["dashboard_title"], tuple(member_tiles))
            )
    return uses


# --- Reconciliation with Gold ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class Reconciled:
    product: str
    column: str

    @property
    def table(self) -> str:
        return f"gold.{self.product}"


def reconciled_columns(checks: Optional[Sequence[semantic.ReconciliationCheck]] = None) -> Dict[str, List[Reconciled]]:
    """Measure (``orders.revenue``) -> the Gold product columns it must reproduce after every publish."""
    checks = semantic.load_reconciliation() if checks is None else checks
    result: Dict[str, List[Reconciled]] = {}
    for check in checks:
        for column, member in check.columns.items():
            if column not in check.keys:
                result.setdefault(member, []).append(Reconciled(check.product, column))
    return result


# --- Measures --------------------------------------------------------------------------------------------------


@dataclass
class Measure:
    name: str  # cube.measure
    description: str
    type: str
    owner: str
    version: str
    views: List[str]
    dashboards: List[DashboardUse] = field(default_factory=list)
    reconciled: List[Reconciled] = field(default_factory=list)

    @property
    def cube(self) -> str:
        return self.name.split(".", 1)[0]

    @property
    def member(self) -> str:
        return self.name.split(".", 1)[1]

    @property
    def url(self) -> str:
        return f"/metrics/{self.name}"

    @property
    def is_rate(self) -> bool:
        return self.member.endswith("_rate")

    @property
    def is_money(self) -> bool:
        """An amount in the order's currency: the semantic layer never converts currencies."""
        text = self.description.lower()
        return self.type in ("sum", "avg") and ("currency" in text or "amount" in text)


def measures(
    listing: Mapping[str, Any],
    uses: Mapping[str, List[DashboardUse]],
    reconciled: Mapping[str, List[Reconciled]],
) -> List[Measure]:
    result = []
    for raw in listing["measures"]:
        views = list(raw.get("also_in_views") or [])
        dashboards: Dict[str, DashboardUse] = {}
        for view_member in views:
            for use in uses.get(view_member, []):
                known = dashboards.get(use.slug)
                dashboards[use.slug] = use if known is None else DashboardUse(use.slug, use.title, known.tiles + use.tiles)
        result.append(
            Measure(
                name=raw["name"],
                description=raw.get("description") or "",
                type=raw.get("type") or "",
                owner=raw.get("owner") or "",
                version=raw.get("version") or "",
                views=views,
                dashboards=sorted(dashboards.values(), key=lambda use: use.title),
                reconciled=list(reconciled.get(raw["name"], [])),
            )
        )
    return result


def by_cube(items: Sequence[Measure]) -> List[Tuple[str, List[Measure]]]:
    """Measures grouped by cube, cubes with dashboards first, then in the semantic model's order."""
    groups: Dict[str, List[Measure]] = {}
    for measure in items:
        groups.setdefault(measure.cube, []).append(measure)
    return sorted(groups.items(), key=lambda group: not any(measure.dashboards for measure in group[1]))


def find(items: Sequence[Measure], name: str) -> Measure:
    for measure in items:
        if measure.name == name:
            return measure
    raise UnknownMeasure(name)


# --- The query form --------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Member:
    name: str
    type: str

    @property
    def label(self) -> str:
        cube, member = self.name.split(".", 1)
        return f"{member.replace('_', ' ')} ({cube})"


def members_for(listing: Mapping[str, Any], cube: str) -> Tuple[List[Member], List[Member]]:
    """(group-by dimensions, time dimensions) a measure of ``cube`` can use: its cube's, then its joins'.

    Identifiers (``*_id``) are left out: grouping a measure by them gives one row per record."""
    cubes = [cube] + list(listing.get("joins", {}).get(cube, []))
    dimensions, times = [], []
    for name in cubes:
        for raw in listing.get("dimensions", {}).get(name, []):
            member = Member(raw["name"], raw.get("type") or "")
            if member.type == "time":
                times.append(member)
            elif not member.name.endswith("_id"):
                dimensions.append(member)
    return dimensions, times


@dataclass(frozen=True)
class QueryForm:
    by: str = ""
    time: str = ""
    grain: str = ""
    start: str = ""
    end: str = ""
    limit: int = DEFAULT_LIMIT

    def params(self) -> Dict[str, str]:
        """The form as query parameters, without the defaults (the page's shareable URL)."""
        values = {"by": self.by, "time": self.time, "grain": self.grain, "from": self.start, "to": self.end}
        result = {key: value for key, value in values.items() if value}
        if self.limit != DEFAULT_LIMIT:
            result["limit"] = str(self.limit)
        return result

    def query_string(self) -> str:
        params = self.params()
        return f"?{urlencode(params)}" if params else ""


def _date(value: str, label: str) -> str:
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError:
        raise BadQuery(f"{label} must be a date like 2024-01-31 (got {value!r}).") from None


def parse_form(params: Mapping[str, str], listing: Mapping[str, Any], measure: Measure) -> QueryForm:
    """The query form from request parameters, checked against what the measure can be grouped by."""
    dimensions, times = members_for(listing, measure.cube)
    by = params.get("by", "").strip()
    if by and by not in {member.name for member in dimensions}:
        raise BadQuery(f"{measure.name} cannot be grouped by {by!r}. Pick one of the listed dimensions.")
    time = params.get("time", "").strip()
    if time and time not in {member.name for member in times}:
        raise BadQuery(f"{time!r} is not a date of {measure.cube} or a cube it joins.")
    grain = params.get("grain", "").strip()
    if grain and grain not in listing.get("time_granularities", []):
        raise BadQuery(f"The period must be one of {', '.join(listing.get('time_granularities', []))}.")
    start = _date(params["from"].strip(), "From") if params.get("from", "").strip() else ""
    end = _date(params["to"].strip(), "To") if params.get("to", "").strip() else ""
    if start and end and start > end:
        raise BadQuery("From must not be after To.")
    if (grain or start or end) and not time:
        if not times:
            raise BadQuery(f"{measure.cube} has no date to filter or group by.")
        time = times[0].name
    raw_limit = params.get("limit", "").strip() or str(DEFAULT_LIMIT)
    try:
        limit = int(raw_limit)
    except ValueError:
        raise BadQuery(f"Rows must be a number from 1 to {QUERY_ROW_LIMIT}.") from None
    if not 1 <= limit <= QUERY_ROW_LIMIT:
        raise BadQuery(f"Rows must be a number from 1 to {QUERY_ROW_LIMIT}.")
    return QueryForm(by=by, time=time if (grain or start or end) else "", grain=grain, start=start, end=end, limit=limit)


def tool_arguments(measure: Measure, form: QueryForm) -> Dict[str, Any]:
    """The ``query_metric`` arguments for the form: by a dimension (largest first), or over time (oldest first)."""
    arguments: Dict[str, Any] = {"measures": [measure.name], "limit": form.limit}
    if form.by:
        arguments["dimensions"] = [form.by]
    if form.time:
        time_range: Dict[str, Any] = {"dimension": form.time}
        if form.start or form.end:
            time_range["date_range"] = [form.start or "1900-01-01", form.end or date.max.isoformat()]
        if form.grain:
            time_range["granularity"] = form.grain
        arguments["time_range"] = time_range
    if form.grain:
        arguments["order"] = {form.time: "asc"}
    elif form.by:
        arguments["order"] = {measure.name: "desc"}
    return arguments


def tool_call(arguments: Mapping[str, Any]) -> str:
    """The ``query_metric`` call an agent would make for the same answer, as Python keyword arguments."""
    lines = [f"    {key}={json.dumps(value)}," for key, value in arguments.items()]
    return "\n".join(["query_metric(", *lines, ")"])


# --- The answer ------------------------------------------------------------------------------------------------


def format_value(value: Any, measure: Measure) -> str:
    """A measure value as a person reads it: counts as integers, rates as percentages, amounts with cents."""
    if value is None:
        return "No value"
    if isinstance(value, str):
        try:
            value = float(value)
        except ValueError:
            return value
    if measure.is_rate:
        return f"{value * 100:,.1f}%"
    if measure.type in ("count", "count_distinct", "count_distinct_approx"):
        return f"{int(round(value)):,}"
    if not measure.is_money and float(value).is_integer():  # units, not money: no cents
        return f"{int(value):,}"
    return f"{value:,.2f}"


def format_period(value: Any, grain: str) -> str:
    """Cube's period start (``2024-03-01T00:00:00.000``) as the period itself (``2024-03``)."""
    text = str(value or "")
    day = text[:10]
    if grain == "year":
        return day[:4]
    if grain == "quarter" and len(day) >= 7:
        return f"{day[:4]} Q{(int(day[5:7]) - 1) // 3 + 1}"
    if grain == "month":
        return day[:7]
    return day


@dataclass
class Answer:
    columns: List[str]
    rows: List[List[str]]
    total: Optional[str]  # a single value, when the query has no dimension
    truncated: bool
    query: Dict[str, Any]
    adds_currencies: bool = False  # an amount not grouped by currency: it may add several currencies


def summarize_answer(answer: Mapping[str, Any], measure: Measure, form: QueryForm, listing: Mapping[str, Any]) -> Answer:
    rows = answer.get("rows") or []
    if not form.by and not form.grain:
        value = rows[0].get(measure.name) if rows else None
        total = format_value(value, measure)
        columns: List[str] = []
        table: List[List[str]] = []
    else:
        total = None
        columns, keys = [], []
        if form.grain:
            columns.append(f"{form.time.split('.', 1)[1].replace('_', ' ')} by {form.grain}")
            keys.append((f"{form.time}.{form.grain}", "period"))
        if form.by:
            columns.append(Member(form.by, "").label)
            keys.append((form.by, "dimension"))
        columns.append(measure.member.replace("_", " "))
        keys.append((measure.name, "measure"))
        table = []
        for row in rows:
            cells = []
            for key, role in keys:
                if role == "period":
                    cells.append(format_period(row.get(key), form.grain))
                elif role == "measure":
                    cells.append(format_value(row.get(key), measure))
                else:
                    cells.append("(empty)" if row.get(key) in (None, "") else str(row.get(key)))
            table.append(cells)
    currency_members = {
        member.name for member in members_for(listing, measure.cube)[0] if member.name.endswith(".currency")
    }
    adds_currencies = measure.is_money and bool(currency_members) and form.by not in currency_members
    return Answer(columns, table, total, bool(answer.get("truncated")), dict(answer.get("query") or {}), adds_currencies)


def chart(answer: Mapping[str, Any], measure: Measure, form: QueryForm) -> Tuple[Optional[charts.Chart], str]:
    """The measure by period as lines (phase 6.4), one per value of the grouping; none without a period."""
    if not form.grain:
        return None, ""
    return charts.measure_by_period(
        answer.get("rows") or [], f"{form.time}.{form.grain}", measure.name, form.by,
        lambda period: format_period(period, form.grain), lambda value: format_value(value, measure),
        measure.member.replace("_", " ").capitalize(),
    )
