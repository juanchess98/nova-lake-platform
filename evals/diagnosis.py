"""Scenarios, the diagnosis an agent returns, and how a diagnosis is scored."""

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import yaml

from evals.faults import Fault

SCENARIOS_PATH = Path(__file__).with_name("scenarios.yaml")

RUN_OUTCOMES = ("failed", "succeeded_with_warnings", "succeeded")
ROOT_CAUSES = (
    "missing_source_file",
    "empty_source_file",
    "missing_columns",
    "unexpected_columns",
    "invalid_values",
    "broken_references",
    "cdc_connector_down",
    "wal_retained",
    "none",
)
# The dataset of a diagnosis whose cause affects every entity (the CDC feed as a whole).
ALL_DATASETS = "all"

# Score weights: the root cause and the broken dataset matter most; naming the evidence (checks) and the
# run outcome complete the diagnosis.
WEIGHTS = {"root_cause": 0.4, "dataset": 0.3, "checks": 0.2, "run_outcome": 0.1}
PASS_SCORE = 0.7


@dataclass(frozen=True)
class Expected:
    run_outcome: str
    root_cause: str
    dataset: str
    checks: Tuple[str, ...] = ()


@dataclass(frozen=True)
class Scenario:
    id: str
    title: str
    description: str
    faults: Tuple[Fault, ...]
    expected: Expected

    @property
    def source(self) -> str:
        """Where the run loads Bronze from: the live CDC feed for feed faults, else injected CSV files."""
        return "cdc" if any(fault.on_feed for fault in self.faults) else "csv"


def load_scenarios(path: Path = SCENARIOS_PATH) -> List[Scenario]:
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    scenarios = []
    for raw in document["scenarios"]:
        expected = raw["expected"]
        if expected["root_cause"] not in ROOT_CAUSES or expected["run_outcome"] not in RUN_OUTCOMES:
            raise ValueError(f"Scenario {raw['id']}: unknown root_cause or run_outcome")
        scenarios.append(
            Scenario(
                id=raw["id"],
                title=raw["title"],
                description=raw["description"].strip(),
                faults=tuple(Fault(f["kind"], f.get("entity", ""), dict(f.get("params", {}))) for f in raw["faults"]),
                expected=Expected(
                    expected["run_outcome"], expected["root_cause"], expected["dataset"], tuple(expected.get("checks", []))
                ),
            )
        )
    return scenarios


@dataclass
class Diagnosis:
    run_outcome: str = ""
    root_cause: str = ""
    dataset: str = ""
    failed_checks: List[str] = field(default_factory=list)
    summary: str = ""
    evidence: List[str] = field(default_factory=list)
    recommended_action: str = ""

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "Diagnosis":
        def text(key: str) -> str:
            return str(data.get(key) or "").strip()

        def items(key: str) -> List[str]:
            value = data.get(key) or []
            return [str(item) for item in (value if isinstance(value, list) else [value])]

        return cls(
            run_outcome=text("run_outcome").lower(),
            root_cause=text("root_cause").lower(),
            dataset=text("dataset").lower(),
            failed_checks=items("failed_checks"),
            summary=text("summary"),
            evidence=items("evidence"),
            recommended_action=text("recommended_action"),
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "run_outcome": self.run_outcome,
            "root_cause": self.root_cause,
            "dataset": self.dataset,
            "failed_checks": self.failed_checks,
            "summary": self.summary,
            "evidence": self.evidence,
            "recommended_action": self.recommended_action,
        }


def extract_json(text: str) -> Optional[Dict[str, Any]]:
    """The diagnosis object from an agent's final message (bare JSON or a fenced ```json block)."""
    fenced = re.findall(r"```(?:json)?\s*(\{.*?\})\s*```", text, flags=re.S)
    candidates = fenced + [text[text.find("{"): text.rfind("}") + 1]] if "{" in text else fenced
    for candidate in candidates:
        try:
            value = json.loads(candidate)
        except ValueError:
            continue
        if isinstance(value, dict):
            return value
    return None


def _normalize_dataset(name: str) -> str:
    """Accept "orders", "silver.orders", "novalake.bronze.orders", or "data/raw/orders.csv"."""
    name = name.strip().lower().removesuffix(".csv")
    return re.split(r"[./]", name)[-1]


def _normalize_check(check: str) -> str:
    """Accept "bronze/orders:has_contract_columns" and "bronze.orders: has_contract_columns"."""
    check = check.strip().lower().replace(" ", "")
    asset, _, name = check.partition(":")
    return f"{asset.replace('novalake.', '').replace('.', '/')}:{name}"


@dataclass(frozen=True)
class Score:
    total: float
    parts: Dict[str, float]

    @property
    def passed(self) -> bool:
        return self.total >= PASS_SCORE


def score(expected: Expected, diagnosis: Diagnosis) -> Score:
    parts = {
        "root_cause": float(diagnosis.root_cause == expected.root_cause),
        "dataset": float(_normalize_dataset(diagnosis.dataset) == expected.dataset),
        "run_outcome": float(diagnosis.run_outcome == expected.run_outcome),
    }
    if expected.checks:
        named = {_normalize_check(check) for check in diagnosis.failed_checks}
        parts["checks"] = sum(_normalize_check(check) in named for check in expected.checks) / len(expected.checks)
    else:
        parts["checks"] = 1.0
    total = round(sum(WEIGHTS[name] * value for name, value in parts.items()), 3)
    return Score(total, parts)
