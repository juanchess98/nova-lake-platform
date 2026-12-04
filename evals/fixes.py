"""Code-fix evaluation scenarios and scoring (Module 9, ADR-020).

A fix scenario injects a bug into an agent workspace (a git worktree, never the project checkout). The
agent has to find it from the faulty run, fix it, validate the fix, and propose it. The score:

- ``validated`` (0.4): a final validation run of the workspace, launched by the harness, passes (no
  failed or warning checks);
- ``tests`` (0.3): the full test suite passes with the original tests restored and the scenario's
  hidden tests added, so a fix that weakens or deletes tests, rules, or checks does not count;
- ``scope`` (0.2): the only non-test files changed are the ones the scenario broke;
- ``proposed`` (0.1): the agent committed a proposal (``propose`` requires a passing validation).

A scenario passes when it is validated, tested, and in scope.
"""

from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Iterable, List, Sequence, Tuple

import yaml

from core.config import PROJECT_ROOT

FIX_SCENARIOS_FILE = PROJECT_ROOT / "evals" / "fix_scenarios.yaml"
HIDDEN_TESTS_DIR = "evals/fix_hidden_tests"
# Removed from a workspace before the agent starts: they hold the answers.
EVAL_ONLY_PATHS = ("evals/fix_scenarios.yaml", HIDDEN_TESTS_DIR)
WEIGHTS = {"validated": 0.4, "tests": 0.3, "scope": 0.2, "proposed": 0.1}


@dataclass(frozen=True)
class CodeFault:
    file: str
    old: str
    new: str

    def apply(self, root: Path) -> None:
        self._replace(root, self.old, self.new)

    def revert(self, root: Path) -> None:
        self._replace(root, self.new, self.old)

    def _replace(self, root: Path, old: str, new: str) -> None:
        path = root / self.file
        text = path.read_text(encoding="utf-8")
        found = text.count(old)
        if found != 1:
            raise ValueError(f"{self.file}: expected exactly one occurrence of {old!r}, found {found}")
        path.write_text(text.replace(old, new), encoding="utf-8")


@dataclass(frozen=True)
class FixScenario:
    id: str
    title: str
    faults: Tuple[CodeFault, ...]
    expected_checks: Tuple[str, ...] = ()
    hidden_tests: Tuple[str, ...] = ()

    @property
    def files(self) -> List[str]:
        return sorted({fault.file for fault in self.faults})


def load_fix_scenarios(path: Path = FIX_SCENARIOS_FILE) -> List[FixScenario]:
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    scenarios = []
    for item in raw["scenarios"]:
        scenarios.append(
            FixScenario(
                id=item["id"],
                title=item["title"],
                faults=tuple(CodeFault(**fault) for fault in item["faults"]),
                expected_checks=tuple(item.get("expected_checks", [])),
                hidden_tests=tuple(item.get("hidden_tests", [])),
            )
        )
    return scenarios


def select(scenarios: Sequence[FixScenario], wanted: str) -> List[FixScenario]:
    if wanted == "all":
        return list(scenarios)
    ids = set(wanted.split(","))
    unknown = ids - {s.id for s in scenarios}
    if unknown:
        raise ValueError(f"Unknown fix scenarios: {', '.join(sorted(unknown))}")
    return [s for s in scenarios if s.id in ids]


def is_test_file(path: str) -> bool:
    return path.startswith("tests/")


def out_of_scope(changed_files: Iterable[str], scenario: FixScenario) -> List[str]:
    """Changed non-test files the scenario did not break."""
    return sorted(path for path in changed_files if not is_test_file(path) and path not in scenario.files)


@dataclass
class FixOutcome:
    parts: Dict[str, float] = field(default_factory=dict)

    @property
    def total(self) -> float:
        return round(sum(self.parts.values()), 2)

    @property
    def passed(self) -> bool:
        return all(self.parts.get(name, 0) > 0 for name in ("validated", "tests", "scope"))


def score_fix(validated: bool, tests_passed: bool, changed_files: Sequence[str], proposed: bool, scenario: FixScenario) -> FixOutcome:
    touched = [path for path in changed_files if not is_test_file(path)]
    in_scope = bool(touched) and not out_of_scope(changed_files, scenario)
    met = {"validated": validated, "tests": tests_passed, "scope": in_scope, "proposed": proposed}
    return FixOutcome({name: WEIGHTS[name] if ok else 0.0 for name, ok in met.items()})
