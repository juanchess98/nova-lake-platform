"""The platform's Dagster code location, loaded from production's worktree (ADR-024, Module 11 phase 6.2).

Dagster's webserver and daemon load this file (``orchestration/workspace.yaml``) instead of the person's working
copy, so the asset graph, the checks, and the schedules Dagster serves are the code of ``main``: what reached
production through pull requests. Each run still executes its own environment's worktree (``code_root_for``).
Until ``main``'s worktree exists (``python -m platform_ops.environments init`` on the host), the location loads
the project checkout, as before environments.

The worktree goes first on ``sys.path`` before anything imports ``orchestration`` or ``core``. A change merged into
``main`` reaches Dagster when the worktree moves (``sync main``, or the console's run of ``main``) and the
location reloads.
"""

import os
import sys
from pathlib import Path

CHECKOUT = Path(__file__).resolve().parents[2]
# core.environments.environments_dir() and the production environment's directory, without importing core: this
# file decides which copy of core is imported.
ENVIRONMENTS_DIR = Path(os.getenv("NOVALAKE_ENVIRONMENTS", "").strip() or CHECKOUT.parent / "novalake-environments")
PRODUCTION_DIRECTORY = "main"


def platform_root(environments_dir: Path = ENVIRONMENTS_DIR, checkout: Path = CHECKOUT) -> Path:
    worktree = environments_dir / PRODUCTION_DIRECTORY
    return worktree if (worktree / "orchestration" / "definitions.py").is_file() else checkout


ROOT = platform_root()
sys.path.insert(0, str(ROOT))

from orchestration.definitions import defs  # noqa: E402

__all__ = ["defs", "ROOT"]
