"""The features page's facts (ADR-024, Module 11 phase 6.2), as plain data.

A feature is a git branch and a Nessie branch named ``feature/<name>``, created from the environment features start
from (``dev``), with its own worktree, runs, and checks. The page shows each feature with its latest run and checks,
the tables its data changed against its environment, and where its promotion stands; the long-lived environments
that are promoted (``dev`` to ``uat``, ``uat`` to ``main``) the same way; and agent workspaces (ADR-020) as features
owned by an agent. Everything comes from the read tier (``list_environments``, ``get_run_status``).

Promotion needs the latest pipeline run, at the commit being promoted, to have passed. The page can tell whether the
latest run passed and which commit it ran; the action itself checks the commit against the branch.
"""

import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional
from urllib.parse import urlencode

from core import actions
from core.environments import resolve
from platform_console import home, links
from platform_console.operations import run_state


@dataclass(frozen=True)
class Promotion:
    """Where a promotion stands: a state for the design system, a sentence, and whether it can be opened."""

    state: str
    text: str
    ready: bool
    target: Optional[str]
    pulls_url: Optional[str] = None


@dataclass
class LatestRun:
    run_id: str
    status: str
    started_ago: str
    commit: str
    uncommitted: bool
    failed_checks: List[str] = field(default_factory=list)
    warning_checks: List[str] = field(default_factory=list)

    @property
    def state(self) -> str:
        return run_state(self.status)

    @property
    def url(self) -> str:
        return f"/runs/{self.run_id}"


@dataclass
class FeatureRow:
    name: str
    kind: str  # environment, feature, or agent
    git_branch: str
    nessie_branch: Optional[str]
    created_from: Optional[str]
    latest_run: Optional[LatestRun]
    changed_tables: List[str]
    promotion: Optional[Promotion]

    @property
    def show_url(self) -> str:
        return f"/?{urlencode({'env': self.name})}"


def promotion_target(name: str) -> Optional[str]:
    try:
        return actions.promotion_target(resolve(name)).name
    except ValueError:
        return None


def promotion(name: str, latest: Optional[LatestRun]) -> Optional[Promotion]:
    """Where the promotion of an environment or feature stands, from its latest pipeline run."""
    target = promotion_target(name)
    if target is None:
        return None
    pulls = links.pull_requests(resolve(name).git_branch, resolve(target).git_branch)
    if latest is None:
        return Promotion("idle", f"Run the pipeline before promoting into {target}.", False, target, pulls)
    if latest.state == "running":
        return Promotion("idle", f"The latest run is {latest.status.lower()}; promotion waits for it.", False, target, pulls)
    if latest.status != "SUCCESS":
        return Promotion("failed", f"The latest run failed: fix it, run again, then promote into {target}.", False, target, pulls)
    if not latest.commit:
        return Promotion(
            "warning", "The latest run recorded no commit: run the pipeline from the console before promoting.", False,
            target, pulls,
        )
    if latest.uncommitted:
        return Promotion(
            "warning", f"The latest run included uncommitted changes to {latest.commit[:8]}: commit them, run again, "
            "then promote.", False, target, pulls,
        )
    return Promotion(
        "ok", f"The latest run passed at {latest.commit[:8]}: it can be promoted into {target} at that commit.", True,
        target, pulls,
    )


def latest_run(run: Optional[Dict[str, Any]], status: Optional[Dict[str, Any]] = None, now: Optional[float] = None) -> Optional[LatestRun]:
    if not run:
        return None
    now = time.time() if now is None else now
    tags = run.get("tags") or {}
    start = run.get("start_time")
    status = status or {}
    return LatestRun(
        run_id=run["run_id"],
        status=run.get("status", "UNKNOWN"),
        started_ago=home.ago(now - start) if start else "",
        commit=tags.get(actions.COMMIT_TAG, ""),
        uncommitted=tags.get(actions.DIRTY_TAG) == "true",
        failed_checks=[f"{c['asset']}: {c['check']}" for c in status.get("failed_checks", [])],
        warning_checks=[f"{c['asset']}: {c['check']}" for c in status.get("warning_checks", [])],
    )


def rows(
    listing: Dict[str, Any], run_status: Callable[[str], Dict[str, Any]], now: Optional[float] = None
) -> Dict[str, List[FeatureRow]]:
    """The page's rows: ``environments`` that are promoted (not production), ``features``, and ``agents``.
    ``run_status`` is the read tool ``get_run_status``, asked for each latest run's checks; a run it cannot read
    still shows, without checks."""

    def checks(run: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        if not run or run.get("status") in home.RUNNING_STATES:
            return None
        try:
            return run_status(run["run_id"])
        except Exception:  # noqa: BLE001 - the row shows without its checks
            return None

    result: Dict[str, List[FeatureRow]] = {"environments": [], "features": [], "agents": []}
    for entry in listing.get("environments", []):
        if entry.get("production"):
            continue
        latest = latest_run(entry.get("latest_run"), checks(entry.get("latest_run")), now)
        row = FeatureRow(
            name=entry["name"],
            kind=entry["kind"],
            git_branch=entry["git_branch"],
            nessie_branch=entry["nessie_branch"] if entry.get("nessie_hash") else None,
            created_from=entry.get("created_from") or entry.get("promoted_from"),
            latest_run=latest,
            changed_tables=list(entry.get("changed_tables") or []),
            promotion=promotion(entry["name"], latest),
        )
        result["features" if entry["kind"] == "feature" else "environments"].append(row)
    for workspace in listing.get("agent_workspaces", []):
        latest = latest_run(workspace.get("latest_run"), checks(workspace.get("latest_run")), now)
        result["agents"].append(FeatureRow(
            name=workspace["id"], kind="agent", git_branch=workspace["git_branch"], nessie_branch=None,
            created_from=None, latest_run=latest, changed_tables=[], promotion=None,
        ))
    return result
