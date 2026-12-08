"""Charts for the console (ADR-024, Module 11 phase 6.4): geometry as data, drawn by ``templates/_charts.html``.

Every chart is server-rendered HTML: positions are percentages of the plot, so a chart fits a phone and a desktop
without scaling its text. Lines are one SVG with non-scaling strokes; bars, dots, and labels are elements placed
by percentage. Each chart carries its table view (the same values, readable without hovering) and the text of
each hover target, which ``static/js/console.js`` shows on hover and keyboard focus.

Color follows the job: one series takes the accent (``--series-1``); several take the categorical slots in fixed
order (``--series-1`` to ``--series-8``, validated for color vision deficiencies on both themes); a run's steps
take their layer's color; thresholds take the state colors and always carry a word.
"""

import math
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

MAX_SERIES = 8  # categorical slots; more series show as a table only


@dataclass(frozen=True)
class Tick:
    position: float  # percent: from the bottom for the y axis, from the left for the x axis
    label: str
    minor: bool = False  # hidden on narrow screens


@dataclass(frozen=True)
class Dot:
    x: float
    y: float
    slot: int = 1
    hollow: bool = False  # a secondary encoding (for example a run that did not publish), named in the key


@dataclass(frozen=True)
class Bar:
    left: float
    width: float
    height: float  # percent of the plot, from the baseline
    slot: int = 1
    color: str = ""  # a design token (a layer) instead of a series slot
    mark: str = ""  # a state drawn at the bar's foot: failed, warning


@dataclass(frozen=True)
class Band:
    """A hover and focus target: a vertical slice of the plot (line charts: a crosshair at ``x``)."""

    left: float
    width: float
    x: float
    value: str  # the tooltip's strong line
    label: str  # the tooltip's second line
    href: str = ""


@dataclass(frozen=True)
class Rule:
    """A horizontal threshold, with its word (never color alone)."""

    y: float
    label: str
    state: str  # warning, failed


@dataclass(frozen=True)
class Line:
    name: str
    slot: int
    points: str  # SVG polyline points in a 100 x 100 box, y down


@dataclass
class Chart:
    kind: str  # line, columns
    title: str
    summary: str  # the accessible name: what the chart shows, in a sentence
    y_ticks: List[Tick] = field(default_factory=list)
    x_ticks: List[Tick] = field(default_factory=list)
    lines: List[Line] = field(default_factory=list)
    dots: List[Dot] = field(default_factory=list)
    bars: List[Bar] = field(default_factory=list)
    bands: List[Band] = field(default_factory=list)
    rules: List[Rule] = field(default_factory=list)
    legend: List[Tuple[int, str]] = field(default_factory=list)  # (slot, name), for two series or more
    keys: List[Tuple[str, str]] = field(default_factory=list)  # (mark, meaning): hollow dots, state marks
    table_columns: List[str] = field(default_factory=list)
    table_rows: List[List[str]] = field(default_factory=list)
    unit: str = ""  # the y axis's unit, said once above it


# --- Scales and labels -----------------------------------------------------------------------------------------


def nice_step(span: float, count: int = 4) -> float:
    raw = span / max(1, count)
    magnitude = 10 ** math.floor(math.log10(raw)) if raw > 0 else 1
    for factor in (1, 2, 2.5, 5, 10):
        if raw <= factor * magnitude:
            return factor * magnitude
    return 10 * magnitude


def nice_scale(top: float, count: int = 4) -> Tuple[float, List[float]]:
    """A clean axis from zero: the top tick at or above ``top``, and the tick values."""
    if top <= 0:
        return 1.0, [0.0, 1.0]
    step = nice_step(top, count)
    ceiling = math.ceil(top / step - 1e-9) * step
    ticks = [round(index * step, 10) for index in range(int(round(ceiling / step)) + 1)]
    return ceiling, ticks


def number(value: float, compact: bool = False) -> str:
    """Axis numbers: in full under 10,000, then compact (12K, 3.4M); ``compact`` for every tick of an axis that
    reaches 10,000 (one style per axis)."""
    if abs(value) < (1000 if compact else 10_000):
        return f"{value:,.0f}" if float(value).is_integer() or abs(value) >= 100 else f"{value:,.2g}"
    for limit, suffix in ((1e9, "B"), (1e6, "M"), (1e3, "K")):
        if abs(value) >= limit:
            scaled = value / limit
            return f"{scaled:,.0f}{suffix}" if scaled >= 100 or scaled.is_integer() else f"{scaled:,.1f}{suffix}"
    return f"{value:,.0f}"


def duration(seconds: float) -> str:
    seconds = max(0.0, float(seconds))
    if seconds < 60:
        return f"{seconds:.0f} s"
    if seconds < 3600:
        minutes, rest = divmod(round(seconds), 60)
        return f"{minutes} min {rest} s" if rest and minutes < 10 else f"{round(seconds / 60)} min"
    hours = seconds / 3600
    return f"{hours:.1f} h" if hours < 48 else f"{hours / 24:.1f} days"


def when(timestamp: float, with_time: bool = True) -> str:
    moment = datetime.fromtimestamp(timestamp, tz=timezone.utc)
    return moment.strftime("%d %b %H:%M UTC" if with_time else "%d %b").lstrip("0")


def _y_ticks(ticks: Sequence[float], top: float) -> List[Tick]:
    compact = top >= 10_000
    return [Tick(100 * value / top, number(value, compact)) for value in ticks]


def _spread(count: int) -> List[float]:
    """Evenly spaced x positions (percent) for ``count`` points, inset so end dots stay inside the plot."""
    if count == 1:
        return [50.0]
    inset = 4.0
    return [inset + index * (100 - 2 * inset) / (count - 1) for index in range(count)]


def _x_ticks(positions: Sequence[float], labels: Sequence[str], most: int = 6) -> List[Tick]:
    """At most ``most`` labels, ends included; every other one is minor (hidden on narrow screens)."""
    count = len(positions)
    if count == 0:
        return []
    chosen = sorted({round(index * (count - 1) / max(1, min(most, count) - 1)) for index in range(min(most, count))})
    distinct = []
    for index in chosen:  # several runs a day share a date: label it once
        if not distinct or labels[index] != labels[distinct[-1]]:
            distinct.append(index)
    return [Tick(positions[index], labels[index], minor=order % 2 == 1 and order != len(distinct) - 1)
            for order, index in enumerate(distinct)]


def _bands(positions: Sequence[float], values: Sequence[str], labels: Sequence[str], hrefs: Optional[Sequence[str]] = None) -> List[Band]:
    """One target per x position, reaching halfway to its neighbors."""
    bands = []
    for index, x in enumerate(positions):
        left = 0.0 if index == 0 else (positions[index - 1] + x) / 2
        right = 100.0 if index == len(positions) - 1 else (x + positions[index + 1]) / 2
        bands.append(Band(left, right - left, x, values[index], labels[index], (hrefs or [""] * len(positions))[index]))
    return bands


def _columns(count: int) -> List[Tuple[float, float]]:
    """(left, width) of ``count`` columns: each at most ~24px wide on a desktop plot, the rest of its slot air."""
    slot = 100 / max(1, count)
    width = min(slot * 0.6, 3.2)
    return [(index * slot + (slot - width) / 2, width) for index in range(count)]


# --- The charts ------------------------------------------------------------------------------------------------


def row_counts(history: Mapping[str, Any]) -> Optional[Chart]:
    """A table's rows at each pipeline run that wrote it, oldest to newest. A run that did not publish into the
    environment shows as a hollow dot: its rows stayed on the run's branch."""
    entries = [entry for entry in reversed(history.get("entries", [])) if entry.get("row_count") is not None]
    if len(entries) < 2:
        return None
    top, ticks = nice_scale(max(entry["row_count"] for entry in entries))
    xs = _spread(len(entries))
    ys = [100 * entry["row_count"] / top for entry in entries]
    labels = [when(entry["time"]) for entry in entries]
    hollow = [not entry["published"] for entry in entries]
    chart = Chart(
        kind="line", title="Rows at each run",
        summary=f"Rows of {history.get('table', 'the table')} at its last {len(entries)} pipeline runs on {history.get('environment')}, "
                f"from {entries[0]['row_count']:,} to {entries[-1]['row_count']:,}.",
        y_ticks=_y_ticks(ticks, top), x_ticks=_x_ticks(xs, [when(entry["time"], with_time=False) for entry in entries]),
        lines=[Line("Rows", 1, _points(xs, ys))],
        dots=[Dot(x, y, 1, hollow=empty) for x, y, empty in zip(xs, ys, hollow)],
        bands=_bands(xs, [f"{entry['row_count']:,} rows" for entry in entries],
                     [f"{label}, run {entry['run_id'][:8]}" + ("" if entry["published"] else ", not published")
                      for label, entry in zip(labels, entries)],
                     [f"/runs/{entry['run_id']}" for entry in entries]),
        table_columns=["Run", "Written", "Rows", "Published"],
        table_rows=[[entry["run_id"][:8], label, f"{entry['row_count']:,}", "Yes" if entry["published"] else "No"]
                    for label, entry in zip(labels, entries)],
    )
    if any(hollow):
        chart.keys.append(("hollow", "A run that did not publish: its rows stayed on its branch"))
    return chart


def publish_gaps(history: Mapping[str, Any], now: float) -> Optional[Chart]:
    """Hours between consecutive publishes into the environment, and since the last one, against the contract's
    freshness: the warning and failure thresholds are rules with their words."""
    published = sorted(entry["time"] for entry in history.get("entries", []) if entry.get("published"))
    if not published:
        return None
    moments = published + [now]
    gaps = [(moments[index + 1] - moments[index]) / 3600 for index in range(len(published))]
    freshness = history.get("freshness_hours") or {}
    warn, fail = freshness.get("warn_after"), freshness.get("fail_after")
    top, ticks = nice_scale(max(gaps + [value for value in (warn, fail) if value]) * 1.05)
    columns = _columns(len(gaps))

    def state(hours: float) -> str:
        if fail and hours > fail:
            return "failed"
        if warn and hours > warn:
            return "warning"
        return ""

    labels = [f"After the publish of {when(moment)}" for moment in published[:-1]] + [f"Since the last publish, {when(published[-1])}"]
    chart = Chart(
        kind="columns", title="Hours between publishes", unit="hours",
        summary=f"Hours between the last {len(published)} publishes into {history.get('environment')}, and since the last "
                f"one: {gaps[-1]:.1f} hours.",
        y_ticks=_y_ticks(ticks, top),
        x_ticks=_x_ticks([left + width / 2 for left, width in columns],
                         [when(moment, with_time=False) for moment in published[:-1]] + ["Now"]),
        bars=[Bar(left, width, 100 * hours / top, 1, mark=state(hours)) for (left, width), hours in zip(columns, gaps)],
        bands=_bands([left + width / 2 for left, width in columns],
                     [f"{hours:.1f} hours" + {"failed": ", past the failure threshold", "warning": ", past the warning threshold"}.get(state(hours), "")
                      for hours in gaps], labels),
        rules=[rule for rule in (Rule(100 * warn / top, f"Warns after {warn:g} h", "warning") if warn else None,
                                 Rule(100 * fail / top, f"Fails after {fail:g} h", "failed") if fail else None) if rule],
        table_columns=["From", "To", "Hours"],
        table_rows=[[when(moments[index]), "now" if index == len(gaps) - 1 else when(moments[index + 1]), f"{gaps[index]:.1f}"]
                    for index in range(len(gaps))],
    )
    for rule in chart.rules:
        chart.keys.append((f"rule-{rule.state}", rule.label))
    states = {state(hours) for hours in gaps}
    if "failed" in states:
        chart.keys.append(("failed", "Past the contract's failure threshold"))
    if "warning" in states:
        chart.keys.append(("warning", "Past the contract's warning threshold"))
    return chart


def run_durations(runs: Sequence[Mapping[str, Any]], now: float) -> Optional[Chart]:
    """How long each run took, oldest to newest. A failed run, or one that did not publish, carries its state's
    mark under its column; one still running counts up to now."""
    timed = [run for run in reversed(list(runs)) if run.get("start_time")]
    if len(timed) < 2:
        return None
    seconds = [(run.get("end_time") or now) - run["start_time"] for run in timed]
    top_minutes, ticks = nice_scale(max(seconds) / 60)
    columns = _columns(len(timed))
    marks = [run.get("mark", "") for run in timed]
    chart = Chart(
        kind="columns", title="How long each run took", unit="minutes",
        summary=f"Durations of the last {len(timed)} runs, from {duration(min(seconds))} to {duration(max(seconds))}.",
        y_ticks=_y_ticks(ticks, top_minutes),
        x_ticks=_x_ticks([left + width / 2 for left, width in columns], [when(run["start_time"], with_time=False) for run in timed]),
        bars=[Bar(left, width, 100 * (value / 60) / top_minutes, 1, mark=mark)
              for (left, width), value, mark in zip(columns, seconds, marks)],
        bands=_bands([left + width / 2 for left, width in columns],
                     [duration(value) for value in seconds],
                     [f"{run.get('label', run['run_id'][:8])}, {when(run['start_time'])}" for run in timed],
                     [f"/runs/{run['run_id']}" for run in timed]),
        table_columns=["Run", "Started", "Took", "Outcome"],
        table_rows=[[run["run_id"][:8], when(run["start_time"]), duration(value), run.get("outcome", run.get("status", ""))]
                    for run, value in zip(timed, seconds)],
    )
    if "failed" in marks:
        chart.keys.append(("failed", "Failed"))
    if "warning" in marks:
        chart.keys.append(("warning", "Did not publish"))
    return chart


def measure_by_period(
    rows: Sequence[Mapping[str, Any]], period_key: str, value_key: str, by_key: str,
    period_label, value_label, title: str,
) -> Tuple[Optional[Chart], str]:
    """A measure over periods, one line per value of the grouping (in fixed slots, by first appearance in the
    sorted answer). Returns the chart, or None and why it is not drawn."""
    points: Dict[str, Dict[str, float]] = {}
    periods: List[str] = []
    for row in rows:
        period, raw = row.get(period_key), row.get(value_key)
        if period in (None, "") or raw in (None, ""):
            continue
        try:
            value = float(raw)
        except (TypeError, ValueError):
            continue
        name = "(empty)" if by_key and row.get(by_key) in (None, "") else str(row.get(by_key, "")) if by_key else title
        points.setdefault(name, {})[str(period)] = value
        if str(period) not in periods:
            periods.append(str(period))
    periods.sort()
    if len(periods) < 2:
        return None, "A chart needs two periods or more."
    if len(points) > MAX_SERIES:
        return None, f"{len(points)} groups are too many lines to tell apart: the table shows them all."
    names = sorted(points, key=lambda name: (-sum(points[name].values()), name))  # the largest group takes slot 1
    values = [value for series in points.values() for value in series.values()]
    low = min(values)
    top, ticks = nice_scale(max(values))
    if low < 0:
        return None, "Negative values are shown in the table."
    xs = _spread(len(periods))
    position = dict(zip(periods, xs))
    lines, dots = [], []
    for slot, name in enumerate(names, start=1):
        series = points[name]
        coordinates = [(position[period], 100 * series[period] / top) for period in periods if period in series]
        lines.append(Line(name, slot, _points([x for x, _ in coordinates], [y for _, y in coordinates])))
        if len(coordinates) == 1 or len(periods) <= 24:
            dots.extend(Dot(x, y, slot) for x, y in coordinates)
    labels = [period_label(period) for period in periods]
    tips = []
    for period in periods:
        present = [(name, points[name][period]) for name in names if period in points[name]]
        tips.append("; ".join(f"{value_label(value)}" + (f" {name}" if by_key else "") for name, value in present))
    chart = Chart(
        kind="line", title=title,
        summary=f"{title} over {len(periods)} periods" + (f", one line per {len(names)} groups." if by_key else "."),
        y_ticks=_y_ticks(ticks, top), x_ticks=_x_ticks(xs, labels),
        lines=lines, dots=dots, bands=_bands(xs, tips, labels),
        legend=[(slot, name) for slot, name in enumerate(names, start=1)] if len(names) > 1 else [],
    )
    return chart, ""


def _points(xs: Iterable[float], ys: Iterable[float]) -> str:
    return " ".join(f"{x:.2f},{100 - y:.2f}" for x, y in zip(xs, ys))


# --- A run as a timeline ---------------------------------------------------------------------------------------


@dataclass(frozen=True)
class TimelineStep:
    step: str
    left: float
    width: float
    status: str  # SUCCESS, FAILURE, SKIPPED, IN_PROGRESS, ...
    took: str


@dataclass
class TimelineLayer:
    key: str  # a layer token: bronze, silver, gold, model, or platform
    name: str
    steps: List[TimelineStep]


@dataclass
class Timeline:
    layers: List[TimelineLayer]
    ticks: List[Tick]
    total: str
    running: bool


def run_timeline(
    timings: Mapping[str, Mapping[str, Any]], layers: Sequence[Tuple[str, str, Sequence[Tuple[str, str]]]], now: float
) -> Optional[Timeline]:
    """Each step of a run as a bar from its start to its end, grouped by layer in the order the run page lists
    them. A step not started yet has no bar; one still running reaches now."""
    started = [timing["start"] for timing in timings.values() if timing.get("start")]
    if not started:
        return None
    begin = min(started)
    finish = max([timing.get("end") or now for timing in timings.values() if timing.get("start")] + [begin + 1])
    span = finish - begin
    _, ticks = nice_scale(span / 60, 4)
    tick_list = [Tick(100 * minutes * 60 / span, f"{minutes:g} min", minor=index % 2 == 1)
                 for index, minutes in enumerate(ticks) if minutes * 60 <= span * 1.001]
    grouped = []
    for key, name, steps in layers:
        rows = []
        for step, status in steps:
            timing = timings.get(step) or {}
            if not timing.get("start"):
                rows.append(TimelineStep(step, 0, 0, status, ""))
                continue
            end = timing.get("end") or now
            rows.append(TimelineStep(step, 100 * (timing["start"] - begin) / span,
                                     max(0.6, 100 * (end - timing["start"]) / span), status, duration(end - timing["start"])))
        grouped.append(TimelineLayer(key, name, rows))
    running = any(timing.get("start") and not timing.get("end") for timing in timings.values())
    return Timeline(grouped, tick_list, duration(span), running)


# --- Lineage one step up and down ------------------------------------------------------------------------------


@dataclass(frozen=True)
class GraphNode:
    label: str
    href: str
    layer: str  # a layer token, or "file"
    y: float  # percent, the node's center in its column


@dataclass
class LineageGraph:
    upstream: List[GraphNode]
    center: GraphNode
    downstream: List[GraphNode]
    left_edges: List[str]  # SVG path data in a 100 x 100 box: upstream -> the table
    right_edges: List[str]  # the table -> downstream

    @property
    def rows(self) -> int:
        return max(len(self.upstream), len(self.downstream), 1)


def _column(items: Sequence[Tuple[str, str, str]]) -> List[GraphNode]:
    return [GraphNode(label, href, layer, 100 * (index + 0.5) / len(items)) for index, (label, href, layer) in enumerate(items)]


def lineage_graph(table: str, upstream_tables: Sequence[str], upstream_files: Sequence[str],
                  downstream_tables: Sequence[str]) -> Optional[LineageGraph]:
    """The table between what it reads and what reads it, with an edge to each neighbor."""
    if not (upstream_tables or upstream_files or downstream_tables):
        return None
    upstream = _column([(name, f"/datasets/{name}", name.split(".")[0]) for name in upstream_tables]
                       + [(path, "", "file") for path in upstream_files])
    downstream = _column([(name, f"/datasets/{name}", name.split(".")[0]) for name in downstream_tables])
    center = GraphNode(table, "", table.split(".")[0], 50.0)
    return LineageGraph(
        upstream, center, downstream,
        [f"M 0 {node.y:.2f} C 50 {node.y:.2f}, 50 50, 100 50" for node in upstream],
        [f"M 0 50 C 50 50, 50 {node.y:.2f}, 100 {node.y:.2f}" for node in downstream],
    )
