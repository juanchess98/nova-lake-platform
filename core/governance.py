"""The operating framework as data (ADR-021): ``governance/framework.yaml``.

- ``item_type_for(path)``: which kind of item a file is (the first item type whose pattern matches wins);
- ``change_policy(target)``: for a path or a change id, the decision level, what must change together, and what
  enforces it. The read tool ``get_change_policy`` serves it to agents;
- ``render_framework_doc(text)``: the tables of ``docs/framework.md``, generated from the same data.

No Spark or Dagster dependency: CI scripts, the MCP server, and tests use it.
"""

import fnmatch
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import yaml

from core.config import PROJECT_ROOT

FRAMEWORK_PATH = PROJECT_ROOT / "governance" / "framework.yaml"
FRAMEWORK_DOC = PROJECT_ROOT / "docs" / "framework.md"
REVIEW = "review"  # an enforced_by entry that marks a rule as guidance, checked by review only
VERSION_BUMPS = ("none", "minor", "major")


@dataclass(frozen=True)
class Level:
    id: str
    name: str
    who: str
    can: str
    recorded_in: str


@dataclass(frozen=True)
class ItemType:
    id: str
    name: str
    level: str
    owner: str
    source_of_truth: str
    paths: Tuple[str, ...]
    done: Tuple[str, ...]
    enforced_by: Tuple[str, ...]

    def matches(self, path: str) -> bool:
        return any(fnmatch.fnmatchcase(path, pattern) for pattern in self.paths)


@dataclass(frozen=True)
class Change:
    id: str
    title: str
    level: str
    version_bump: str
    items: Tuple[str, ...]
    together: Tuple[str, ...]
    enforced_by: Tuple[str, ...]
    note: str = ""


@dataclass(frozen=True)
class Framework:
    levels: Dict[str, Level]
    boundaries: Tuple[str, ...]
    item_types: Tuple[ItemType, ...]
    changes: Tuple[Change, ...]

    def item_type(self, item_id: str) -> ItemType:
        return next(item for item in self.item_types if item.id == item_id)

    def change(self, change_id: str) -> Change:
        return next(change for change in self.changes if change.id == change_id)


def parse_framework(document: Dict[str, Any]) -> Framework:
    def items(raw: Dict[str, Any]) -> ItemType:
        return ItemType(
            id=raw["id"],
            name=raw["name"],
            level=raw["level"],
            owner=raw["owner"],
            source_of_truth=raw["source_of_truth"],
            paths=tuple(raw["paths"]),
            done=tuple(raw["done"]),
            enforced_by=tuple(raw["enforced_by"]),
        )

    def change(raw: Dict[str, Any]) -> Change:
        return Change(
            id=raw["id"],
            title=raw["title"],
            level=raw["level"],
            version_bump=raw["version_bump"],
            items=tuple(raw["items"]),
            together=tuple(raw["together"]),
            enforced_by=tuple(raw["enforced_by"]),
            note=raw.get("note", ""),
        )

    return Framework(
        levels={level_id: Level(id=level_id, **raw) for level_id, raw in document["levels"].items()},
        boundaries=tuple(document["boundaries"]),
        item_types=tuple(items(raw) for raw in document["item_types"]),
        changes=tuple(change(raw) for raw in document["changes"]),
    )


@lru_cache(maxsize=None)
def load_framework(path: Path = FRAMEWORK_PATH) -> Framework:
    return parse_framework(yaml.safe_load(Path(path).read_text(encoding="utf-8")))


def normalize_path(path: str) -> str:
    """A repository-relative POSIX path: backslashes, a leading ./, and an absolute project prefix removed."""
    text = path.strip().replace("\\", "/")
    root = PROJECT_ROOT.as_posix().rstrip("/") + "/"
    if text.lower().startswith(root.lower()):
        text = text[len(root) :]
    for prefix in ("./", "/opt/novalake/"):
        if text.startswith(prefix):
            text = text[len(prefix) :]
    return text


def item_type_for(path: str, framework: Optional[Framework] = None) -> Optional[ItemType]:
    framework = framework or load_framework()
    normalized = normalize_path(path)
    return next((item for item in framework.item_types if item.matches(normalized)), None)


def change_policy(target: str, framework: Optional[Framework] = None) -> Dict[str, Any]:
    """The policy for a change id (``add_entity_column``) or a path (new files are classified by pattern)."""
    framework = framework or load_framework()
    target = target.strip()
    change_ids = [change.id for change in framework.changes]
    if target in change_ids:
        change = framework.change(target)
        return {
            "change": _change_dict(change, framework),
            "items": [_item_dict(framework.item_type(item_id), framework) for item_id in change.items],
            "boundaries": list(framework.boundaries),
        }
    item = item_type_for(target, framework)
    if item is None:
        raise ValueError(
            f"{target!r} is neither a change id nor a path any item type covers. "
            f"Change ids: {', '.join(change_ids)}"
        )
    return {
        "path": normalize_path(target),
        "item": _item_dict(item, framework),
        "changes": [_change_dict(change, framework) for change in framework.changes if item.id in change.items],
        "boundaries": list(framework.boundaries),
    }


def _level_dict(level_id: str, framework: Framework) -> Dict[str, str]:
    level = framework.levels[level_id]
    return {"id": level.id, "name": level.name, "who_decides": level.who, "recorded_in": level.recorded_in}


def _item_dict(item: ItemType, framework: Framework) -> Dict[str, Any]:
    return {
        "type": item.id,
        "name": item.name,
        "level": _level_dict(item.level, framework),
        "owner": item.owner,
        "source_of_truth": item.source_of_truth,
        "done_when": list(item.done),
        "enforced_by": list(item.enforced_by),
    }


def _change_dict(change: Change, framework: Framework) -> Dict[str, Any]:
    result = {
        "id": change.id,
        "title": change.title,
        "level": _level_dict(change.level, framework),
        "version_bump": change.version_bump,
        "together": list(change.together),
        "enforced_by": list(change.enforced_by),
    }
    if change.note:
        result["note"] = change.note
    return result


# --- docs/framework.md tables -----------------------------------------------------------------------------------

_SECTION = re.compile(r"(<!-- generated:(?P<name>[a-z_]+) -->\n)(?:.*?\n)?(<!-- end:(?P=name) -->)", re.S)


def _code(values: Tuple[str, ...]) -> str:
    return ", ".join(value if value == REVIEW else f"`{value}`" for value in values)


def _table(header: List[str], rows: List[List[str]]) -> str:
    lines = ["| " + " | ".join(header) + " |", "| " + " | ".join("---" for _ in header) + " |"]
    lines += ["| " + " | ".join(cell.replace("|", "\\|") for cell in row) + " |" for row in rows]
    return "\n".join(lines)


def render_sections(framework: Framework) -> Dict[str, str]:
    levels = _table(
        ["Level", "Who decides", "What they can do", "Recorded in"],
        [[f"{level.id} {level.name}", level.who, level.can, level.recorded_in] for level in framework.levels.values()],
    )
    catalog = _table(
        ["Item type", "Paths", "Level", "Owner", "Source of truth", "Done when", "Enforced by"],
        [
            [
                f"{item.name} (`{item.id}`)",
                _code(item.paths),
                item.level,
                item.owner,
                item.source_of_truth,
                "; ".join(item.done),
                _code(item.enforced_by),
            ]
            for item in framework.item_types
        ],
    )
    routing = _table(
        ["Change", "Level", "Version bump", "Together", "Enforced by"],
        [
            [
                f"{change.title} (`{change.id}`)" + (f". {change.note}" if change.note else ""),
                change.level,
                change.version_bump,
                _code(change.together),
                _code(change.enforced_by),
            ]
            for change in framework.changes
        ],
    )
    boundaries = "\n".join(f"- {boundary}." for boundary in framework.boundaries)
    return {"levels": levels, "item_catalog": catalog, "change_routing": routing, "boundaries": boundaries}


def render_framework_doc(text: str, framework: Optional[Framework] = None) -> str:
    """``text`` with every generated section replaced by its rendering from the framework data."""
    sections = render_sections(framework or load_framework())

    def replace(match: "re.Match[str]") -> str:
        name = match.group("name")
        if name not in sections:
            raise KeyError(f"docs/framework.md has an unknown generated section {name!r}")
        return match.group(1) + sections[name] + "\n" + match.group(3)

    return _SECTION.sub(replace, text)
