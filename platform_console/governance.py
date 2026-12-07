"""The facts of the governance page (Module 11, phase 4): ``/governance``.

The page has two parts:
- the framework's index: decision levels, change types by level, and boundaries. It comes from
  ``governance/framework.yaml`` through ``core.governance``, the same data ``get_change_policy`` serves and
  ``docs/framework.md`` renders;
- a lookup, through the read tool ``get_change_policy``: who decides a change to a path or of a change type, and
  what must change with it.
"""

from dataclasses import dataclass
from typing import Any, Dict, List, Mapping, Optional, Tuple

from core import governance

# Paths a person can try, one per kind of decision.
EXAMPLES = (
    "metadata/datasets.yaml",
    "transformations/silver_to_gold/daily_revenue.py",
    "semantic/model/cubes/orders.yml",
    "platform_console/app.py",
)
TARGET_MAX_LENGTH = 200


@dataclass(frozen=True)
class LevelGroup:
    level: governance.Level
    changes: Tuple[governance.Change, ...]


@dataclass(frozen=True)
class Index:
    levels: Tuple[LevelGroup, ...]
    boundaries: Tuple[str, ...]


def index(framework: Optional[governance.Framework] = None) -> Index:
    """Every level, from observe to architecture, with the change types it decides."""
    framework = framework or governance.load_framework()
    levels = tuple(
        LevelGroup(level, tuple(change for change in framework.changes if change.level == level_id))
        for level_id, level in sorted(framework.levels.items())
    )
    return Index(levels, framework.boundaries)


@dataclass(frozen=True)
class Policy:
    """The answer of ``get_change_policy``, for a template: a path (an item type) or a change type."""

    target: str
    kind: str  # "path" or "change"
    item: Optional[Dict[str, Any]]  # the path's item type
    change: Optional[Dict[str, Any]]  # the change type asked for
    items: List[Dict[str, Any]]  # the item types a change type covers
    changes: List[Dict[str, Any]]  # the change types that apply to the path

    @property
    def level(self) -> Dict[str, Any]:
        return (self.item or self.change or {}).get("level", {})


def summarize(target: str, answer: Mapping[str, Any]) -> Policy:
    if "change" in answer:
        return Policy(target, "change", None, dict(answer["change"]), list(answer.get("items", [])), [])
    return Policy(
        answer.get("path", target), "path", dict(answer["item"]), None, [], list(answer.get("changes", []))
    )


def clean_target(raw: str) -> str:
    """A path or change id as typed: trimmed, with Windows separators, and bounded."""
    return raw.strip().replace("\\", "/")[:TARGET_MAX_LENGTH]
