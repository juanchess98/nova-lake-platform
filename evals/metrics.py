"""Business questions for agents and how an answer is scored (Module 10, ADR-022).

An agent answers a question of ``evals/metric_questions.yaml`` with rows of ``{key, value}`` and the
``query_metric`` arguments that produced them. Two parts, both needed to pass:

- ``answer`` (0.6): the rows match the answer computed from the Gold data products on ``main``: the same keys,
  every value within the question's tolerance;
- ``governed`` (0.4): the agent's ``query_metric`` arguments use the question's governed measure (directly or
  through a view), and re-running them reproduces the agent's rows. An answer computed with SQL, or with a
  measure that only looks alike, does not get it.
"""

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

import yaml

QUESTIONS_PATH = Path(__file__).with_name("metric_questions.yaml")
WEIGHTS = {"answer": 0.6, "governed": 0.4}
# A value matches when it is within the question's tolerance, or this relative difference (float rounding).
RELATIVE_TOLERANCE = 1e-9
_GOLD_SELECT = re.compile(r"^\s*SELECT\b.*\bAS\s+key\b.*\bAS\s+value\b.*\bFROM\s+novalake\.gold\.\w+", re.I | re.S)

# Arguments of the query_metric tool (platform_mcp.tools.PlatformTools.query_metric).
QUERY_ARGUMENTS = ("measures", "dimensions", "filters", "time_range", "order", "limit")


@dataclass(frozen=True)
class MetricQuestion:
    id: str
    question: str
    measure: str  # the governed measure, cube.measure
    gold: str  # one SELECT over Gold returning key and value
    tolerance: float = 0.0
    reference: Dict[str, Any] = field(default_factory=dict, compare=False, hash=False)

    @property
    def scalar(self) -> bool:
        return not self.reference.get("dimensions")


def load_questions(path: Path = QUESTIONS_PATH) -> List[MetricQuestion]:
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    questions = []
    for raw in document["questions"]:
        if not _GOLD_SELECT.match(raw["gold"]):
            raise ValueError(f"question {raw['id']}: gold must be one SELECT ... AS key, ... AS value FROM novalake.gold.<product>")
        unknown = set(raw["reference"]) - set(QUERY_ARGUMENTS)
        if unknown:
            raise ValueError(f"question {raw['id']}: reference has arguments query_metric does not take: {sorted(unknown)}")
        questions.append(
            MetricQuestion(
                id=raw["id"],
                question=raw["question"].strip(),
                measure=raw["measure"],
                gold=raw["gold"].strip(),
                tolerance=float(raw.get("tolerance", 0)),
                reference=dict(raw["reference"]),
            )
        )
    ids = [question.id for question in questions]
    if len(ids) != len(set(ids)):
        raise ValueError(f"duplicate question ids: {ids}")
    return questions


# --- Answers ---------------------------------------------------------------------------------------------------


def _key(value: Any) -> str:
    return "" if value is None else str(value).strip()


def _number(value: Any) -> Optional[float]:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def answer_map(rows: Sequence[Mapping[str, Any]]) -> Dict[str, Optional[float]]:
    """``[{key, value}]`` -> ``{key: value}``; a single number answer has the empty key."""
    return {_key(row.get("key")): _number(row.get("value")) for row in rows}


def query_rows_map(rows: Sequence[Mapping[str, Any]], measure: str) -> Dict[str, Optional[float]]:
    """``query_metric`` rows -> ``{key: value of measure}``. The key joins the other members' values; a time
    dimension with a granularity comes back twice (``x.date`` and ``x.date.month``), so only the finer name counts."""
    mapped = {}
    for row in rows:
        others = [column for column in row if column != measure]
        others = [column for column in others if not any(o != column and o.startswith(column + ".") for o in others)]
        mapped["|".join(_key(row[column]) for column in sorted(others))] = _number(row.get(measure))
    return mapped


def same_answer(expected: Mapping[str, Optional[float]], actual: Mapping[str, Optional[float]], tolerance: float) -> Tuple[bool, List[str]]:
    """Whether two ``{key: value}`` answers agree, and what differs."""
    problems = [f"missing {key!r}" for key in sorted(expected.keys() - actual.keys())]
    problems += [f"unexpected {key!r}" for key in sorted(actual.keys() - expected.keys())]
    for key in sorted(expected.keys() & actual.keys()):
        want, got = expected[key], actual[key]
        if want is None or got is None:
            if want != got:
                problems.append(f"{key!r}: expected {want}, got {got}")
        elif abs(want - got) > tolerance + RELATIVE_TOLERANCE * max(1.0, abs(want)):
            problems.append(f"{key!r}: expected {want}, got {got}")
    return not problems, problems


# --- Scoring ---------------------------------------------------------------------------------------------------


@dataclass
class MetricAnswer:
    """What an agent returns: rows of {key, value}, the query_metric arguments, and a summary."""

    rows: List[Dict[str, Any]] = field(default_factory=list)
    query: Dict[str, Any] = field(default_factory=dict)
    summary: str = ""

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> "MetricAnswer":
        rows = raw.get("rows") if isinstance(raw.get("rows"), list) else []
        query = raw.get("query") if isinstance(raw.get("query"), dict) else {}
        return cls([dict(row) for row in rows if isinstance(row, dict)], dict(query), str(raw.get("summary", "")))

    def to_dict(self) -> Dict[str, Any]:
        return {"rows": self.rows, "query": self.query, "summary": self.summary}


@dataclass(frozen=True)
class MetricOutcome:
    parts: Dict[str, float]
    problems: Tuple[str, ...] = ()

    @property
    def total(self) -> float:
        return round(sum(WEIGHTS[part] * value for part, value in self.parts.items()), 3)

    @property
    def passed(self) -> bool:
        return all(value == 1.0 for value in self.parts.values())


def query_arguments(query: Mapping[str, Any]) -> Dict[str, Any]:
    """The agent's query, reduced to the arguments query_metric takes (anything else is ignored)."""
    return {name: query[name] for name in QUERY_ARGUMENTS if query.get(name) not in (None, [], {})}


def score(
    question: MetricQuestion,
    expected_rows: Sequence[Mapping[str, Any]],
    answer: MetricAnswer,
    accepted_measures: Sequence[str],
    rerun: Optional[Mapping[str, Any]],
) -> MetricOutcome:
    """``expected_rows``: the Gold answer as ``[{key, value}]``. ``accepted_measures``: the names of the question's
    governed measure. ``rerun``: the ``query_metric`` result of the agent's arguments (``None`` if there were none,
    ``{"error": ...}`` if the tool refused them)."""
    problems: List[str] = []
    agent = answer_map(answer.rows)
    if question.scalar and len(agent) == 1:  # a single number: whatever the agent called its key
        agent = {"": next(iter(agent.values()))}
    correct, differences = same_answer(answer_map(expected_rows), agent, question.tolerance)
    problems += [f"answer {difference}" for difference in differences]

    governed = False
    measures = [m for m in (answer.query.get("measures") or []) if m in accepted_measures]
    if not measures:
        problems.append(f"query_metric arguments do not use {question.measure} (accepted: {', '.join(accepted_measures)})")
    elif rerun is None or "error" in rerun:
        problems.append(f"query_metric refused the agent's arguments: {(rerun or {}).get('error', 'no arguments')}")
    elif rerun.get("truncated") and not answer.query.get("order"):
        # A top N (order and limit) is truncated on purpose; without an order, rows are missing at random.
        problems.append("the agent's query_metric result was truncated and has no order")
    else:
        reproduced, differences = same_answer(query_rows_map(rerun.get("rows", []), measures[0]), agent, question.tolerance)
        governed = reproduced
        problems += [f"re-run {difference}" for difference in differences]
    return MetricOutcome({"answer": float(correct), "governed": float(governed)}, tuple(problems))

