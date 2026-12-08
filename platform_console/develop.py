"""Development from the console (ADR-024, Module 11 phase 6.3): open the file that owns a detail in the person's
editor, at its line, with what else changes in the same pull request.

The files and lines come from the read tool ``locate_source``: a feature's worktree when the console shows a
feature, the project checkout otherwise (environment worktrees follow their branch and are never edited). The
console turns each into a ``vscode://`` link with the host path of that tree, which ``run_job`` passes to the
console (``NOVALAKE_HOST_PROJECT_DIR``, ``NOVALAKE_HOST_ENVIRONMENTS_DIR``). Without them the files still show,
without links.
"""

import os
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from platform_console import links

HOST_PROJECT_ENV_VAR = "NOVALAKE_HOST_PROJECT_DIR"
HOST_ENVIRONMENTS_ENV_VAR = "NOVALAKE_HOST_ENVIRONMENTS_DIR"


@dataclass(frozen=True)
class SourceFile:
    path: str
    line: int
    role: str
    url: Optional[str]


@dataclass
class Development:
    target: str
    environment: str
    tree: str
    host_root: Optional[str]
    files: List[SourceFile]
    item: Dict[str, Any]
    changes: List[Dict[str, Any]] = field(default_factory=list)

    @property
    def in_feature(self) -> bool:
        return self.tree == "feature_worktree"

    @property
    def together(self) -> List[Tuple[str, str]]:
        """The paths that change in the same pull request, each with the change types that ask for it."""
        seen: Dict[str, List[str]] = {}
        for change in self.changes:
            for path in change.get("together", []):
                seen.setdefault(path, []).append(change["title"])
        located = {file.path for file in self.files}
        return [(path, "; ".join(titles)) for path, titles in seen.items() if path not in located]


def host_root(result: Dict[str, Any], environ: Optional[Dict[str, str]] = None) -> Optional[str]:
    """The tree's absolute path on the person's machine, or None when the console was not told it."""
    environ = os.environ if environ is None else environ
    if result.get("tree") == "feature_worktree":
        base = (environ.get(HOST_ENVIRONMENTS_ENV_VAR) or "").strip().rstrip("/\\")
        return f"{base}/{result['tree_directory']}" if base and result.get("tree_directory") else None
    base = (environ.get(HOST_PROJECT_ENV_VAR) or "").strip().rstrip("/\\")
    return base or None


def development(result: Dict[str, Any], environ: Optional[Dict[str, str]] = None) -> Development:
    root = host_root(result, environ)
    files = [
        SourceFile(item["path"], item["line"], item["role"],
                   links.editor(f"{root}/{item['path']}", item["line"]) if root else None)
        for item in result.get("files", [])
    ]
    return Development(
        target=result["target"], environment=result["environment"], tree=result["tree"], host_root=root,
        files=files, item=result.get("item", {}), changes=list(result.get("changes", [])),
    )
