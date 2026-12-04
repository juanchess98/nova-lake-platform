"""Code-change evaluation scenarios and scoring (Module 9, ADR-020).

Two kinds of scenario, both prepared in an agent workspace (a git worktree, never the project checkout):

- ``fix`` (``evals/fix_scenarios.yaml``): the harness injects a bug. The agent has to find it from the
  faulty run, fix it, validate the fix, and propose it.
- ``build`` (``evals/build_scenarios.yaml``): the harness removes a Gold data product's job and its
  registry entry, and keeps its contract entry. The agent gets a product request and has to build the
  product from the contract (job, registry entry, tests), validate it, and propose it.

The score:

- ``validated`` (0.4): a final validation run of the workspace, launched by the harness, passes (no
  failed or warning checks);
- ``tests`` (0.3): the full test suite passes with the original tests restored and the scenario's
  hidden tests added, so a fix that weakens or deletes tests, rules, or checks does not count;
- ``scope`` (0.2): the only non-test files changed are the ones the scenario broke or removed (the
  contract is the specification: a build that edits it is out of scope);
- ``proposed`` (0.1): the agent committed a proposal (``propose`` requires a passing validation).

A scenario passes when it is validated, tested, and in scope.
"""

import ast
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Iterable, List, Sequence, Tuple

import yaml

from core.config import PROJECT_ROOT

FIX_SCENARIOS_FILE = PROJECT_ROOT / "evals" / "fix_scenarios.yaml"
BUILD_SCENARIOS_FILE = PROJECT_ROOT / "evals" / "build_scenarios.yaml"
HIDDEN_TESTS_DIR = "evals/fix_hidden_tests"
BUILD_HIDDEN_TESTS_DIR = "evals/build_hidden_tests"
# Removed from a workspace before the agent starts: they hold the answers.
EVAL_ONLY_PATHS = ("evals/fix_scenarios.yaml", HIDDEN_TESTS_DIR, "evals/build_scenarios.yaml", BUILD_HIDDEN_TESTS_DIR)
REGISTRY_FILE = "core/pipeline.py"
SUITES = ("fix", "build")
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


def gold_script(product: str) -> str:
    return f"transformations/silver_to_gold/{product}.py"


def remove_registry_entry(source: str, product: str) -> str:
    """``core/pipeline.py`` without the ``_gold_job(_gold("<product>", ...), ...)`` entry (whole lines)."""
    matches = [
        node
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "_gold_job"
        and node.args
        and isinstance(node.args[0], ast.Call)
        and node.args[0].args
        and isinstance(node.args[0].args[0], ast.Constant)
        and node.args[0].args[0].value == product
    ]
    if len(matches) != 1:
        raise ValueError(f"{REGISTRY_FILE}: expected exactly one _gold_job for {product!r}, found {len(matches)}")
    node = matches[0]
    lines = source.splitlines(keepends=True)
    first, last = node.lineno - 1, node.end_lineno - 1
    if lines[first][: node.col_offset].strip() or lines[last][node.end_col_offset :].strip() not in ("", ","):
        raise ValueError(f"{REGISTRY_FILE}: the {product!r} entry does not stand on its own lines")
    return "".join(lines[:first] + lines[last + 1 :])


@dataclass(frozen=True)
class FixScenario:
    id: str
    title: str
    faults: Tuple[CodeFault, ...] = ()
    expected_checks: Tuple[str, ...] = ()
    hidden_tests: Tuple[str, ...] = ()
    kind: str = "fix"
    product: str = ""  # build: the Gold data product to rebuild
    request: str = ""  # build: what the agent is asked for, besides the contract entry

    @property
    def removed_files(self) -> List[str]:
        """Files the harness deletes from the workspace (build: the product's job)."""
        return [gold_script(self.product)] if self.kind == "build" else []

    @property
    def files(self) -> List[str]:
        """The non-test files the agent is expected to change."""
        changed = {fault.file for fault in self.faults} | set(self.removed_files)
        if self.kind == "build":
            changed.add(REGISTRY_FILE)
        return sorted(changed)

    def prepare(self, root: Path) -> None:
        """Break the workspace: inject the faults, or remove the product's job and registry entry."""
        for fault in self.faults:
            fault.apply(root)
        if self.kind == "build":
            registry = root / REGISTRY_FILE
            registry.write_text(remove_registry_entry(registry.read_text(encoding="utf-8"), self.product), encoding="utf-8")
            (root / gold_script(self.product)).unlink()


def load_fix_scenarios(path: Path = FIX_SCENARIOS_FILE) -> List[FixScenario]:
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    kind = raw.get("kind", "fix")
    scenarios = []
    for item in raw["scenarios"]:
        scenarios.append(
            FixScenario(
                id=item["id"],
                title=item["title"],
                faults=tuple(CodeFault(**fault) for fault in item.get("faults", [])),
                expected_checks=tuple(item.get("expected_checks", [])),
                hidden_tests=tuple(item.get("hidden_tests", [])),
                kind=kind,
                product=item.get("product", ""),
                request=item.get("request", "").strip(),
            )
        )
    return scenarios


def load_build_scenarios(path: Path = BUILD_SCENARIOS_FILE) -> List[FixScenario]:
    return load_fix_scenarios(path)


def load_suite(suite: str) -> List[FixScenario]:
    if suite not in SUITES:
        raise ValueError(f"Unknown suite {suite!r}: use one of {', '.join(SUITES)}")
    return load_fix_scenarios() if suite == "fix" else load_build_scenarios()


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
