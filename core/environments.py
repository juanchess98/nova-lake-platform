"""Environments (ADR-024): named pairs of a git branch (code) and a Nessie branch (data).

``governance/environments.yaml`` defines the long-lived environments (``main``, ``uat``, ``dev``) and how
features are named. Every component asks this module which Nessie branch, lineage namespace, and code an
environment uses, so an environment means the same thing in Dagster, Marquez, Cube, the MCP tools, and the
console.

- Each environment owns its data: its pipeline runs fork ``run-<id>`` from its Nessie branch and merge back
  only when every blocking check passed (write-audit-publish inside the environment).
- A feature (``feature/<name>``) is an environment created from another, with its own git and Nessie branch of
  the same name. It never publishes into the environment it came from.
- The code an environment runs is a git worktree of its branch, outside the project (``environments_dir``),
  kept by the host commands of ``platform_ops`` and mounted read-only in the containers.
"""

import os
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

import yaml

from core.config import DEFAULT_BRANCH, PROJECT_ROOT

ENVIRONMENTS_FILE = PROJECT_ROOT / "governance" / "environments.yaml"
# Where environment worktrees live: the host sibling directory, or the container mount (read-only).
ENVIRONMENTS_DIR_ENV_VAR = "NOVALAKE_ENVIRONMENTS"
CONTAINER_ENVIRONMENTS_DIR = "/opt/novalake-envs"
ENVIRONMENT_NAME_PATTERN = re.compile(r"^[a-z][a-z0-9-]{1,30}$")
FEATURE_NAME_PATTERN = re.compile(r"^[a-z0-9][a-z0-9-]{1,40}$")
ENVIRONMENT = "environment"
FEATURE = "feature"
# The production schedule keeps the name it had before environments, so its state (started or stopped) carries over.
PRODUCTION_SCHEDULE_NAME = "novalake_daily_refresh"


@dataclass(frozen=True)
class Environment:
    name: str
    description: str
    git_branch: str
    nessie_branch: str
    promoted_from: Optional[str]
    schedule: Optional[str]
    lineage_namespace: str
    kind: str = ENVIRONMENT
    # ADR-025: whether the schedule runs as soon as Dagster loads it; a person's start or stop in Dagster wins.
    schedule_running: bool = False

    @property
    def is_production(self) -> bool:
        return self.nessie_branch == DEFAULT_BRANCH

    @property
    def is_feature(self) -> bool:
        return self.kind == FEATURE

    @property
    def schedule_name(self) -> Optional[str]:
        """The Dagster schedule that refreshes this environment, or None when it has no schedule. Defined here so
        the read tools name it without loading the Dagster definitions."""
        if not self.schedule:
            return None
        return PRODUCTION_SCHEDULE_NAME if self.is_production else f"novalake_refresh_{self.name}"

    @property
    def directory(self) -> str:
        """The worktree's directory name (``feature/orders-fix`` -> ``feature--orders-fix``)."""
        return self.name.replace("/", "--")


@dataclass(frozen=True)
class Environments:
    environments: Tuple[Environment, ...]
    feature_prefix: str
    features_created_from: str
    feature_lineage_prefix: str
    remote: str
    repository_url: str = ""

    def names(self) -> Tuple[str, ...]:
        return tuple(environment.name for environment in self.environments)

    def production(self) -> Environment:
        return next(environment for environment in self.environments if environment.is_production)

    def feature(self, name: str) -> Environment:
        """The feature ``feature/<short name>`` (or a short name, which gets the prefix)."""
        short = name[len(self.feature_prefix):] if name.startswith(self.feature_prefix) else name
        if not FEATURE_NAME_PATTERN.match(short):
            raise ValueError(
                f"Invalid feature name {name!r}: {self.feature_prefix}<name>, with lowercase letters, digits, and dashes"
            )
        full = f"{self.feature_prefix}{short}"
        return Environment(
            name=full,
            description=f"Feature {short}, created from {self.features_created_from}.",
            git_branch=full,
            nessie_branch=full,
            promoted_from=None,
            schedule=None,
            lineage_namespace=f"{self.feature_lineage_prefix}{short}",
            kind=FEATURE,
        )

    def get(self, name: str) -> Environment:
        """A long-lived environment by name, or a feature (``feature/<name>``)."""
        for environment in self.environments:
            if environment.name == name:
                return environment
        if name.startswith(self.feature_prefix):
            return self.feature(name)
        raise ValueError(
            f"Unknown environment {name!r}. Environments: {', '.join(self.names())}; "
            f"features are named {self.feature_prefix}<name>."
        )

    def of_branch(self, nessie_branch: str) -> Optional[Environment]:
        """The environment or feature whose data lives on a Nessie branch (None for run-* and other branches)."""
        try:
            environment = self.get(nessie_branch)
        except ValueError:
            return None
        return environment if environment.nessie_branch == nessie_branch else None


def parse_environments(document: Dict[str, Any]) -> Environments:
    if document.get("format") != 1:
        raise ValueError("governance/environments.yaml: format must be 1")
    environments = []
    for entry in document.get("environments") or []:
        environment = Environment(
            name=str(entry["name"]),
            description=str(entry.get("description", "")),
            git_branch=str(entry["git_branch"]),
            nessie_branch=str(entry["nessie_branch"]),
            promoted_from=entry.get("promoted_from"),
            schedule=entry.get("schedule"),
            lineage_namespace=str(entry["lineage_namespace"]),
            schedule_running=_schedule_starts(entry),
        )
        if not ENVIRONMENT_NAME_PATTERN.match(environment.name):
            raise ValueError(f"Invalid environment name {environment.name!r}: lowercase letters, digits, and dashes")
        environments.append(environment)
    features = document.get("features") or {}
    result = Environments(
        environments=tuple(environments),
        feature_prefix=str(features.get("prefix", "feature/")),
        features_created_from=str(features.get("created_from", "")),
        feature_lineage_prefix=str(features.get("lineage_namespace_prefix", "novalake-feature-")),
        remote=str((document.get("repository") or {}).get("remote", "origin")),
        repository_url=str((document.get("repository") or {}).get("url") or "").rstrip("/"),
    )
    _validate(result)
    return result


def _schedule_starts(entry: Dict[str, Any]) -> bool:
    starts = entry.get("schedule_starts", "stopped")
    if starts not in ("running", "stopped"):
        raise ValueError(f"{entry.get('name')}: schedule_starts must be running or stopped (got {starts!r})")
    if starts == "running" and not entry.get("schedule"):
        raise ValueError(f"{entry.get('name')}: schedule_starts is running, but it has no schedule")
    return starts == "running"


def _validate(environments: Environments) -> None:
    names = environments.names()
    if len(set(names)) != len(names):
        raise ValueError("Environment names must be unique")
    for attribute in ("git_branch", "nessie_branch", "lineage_namespace"):
        values = [getattr(environment, attribute) for environment in environments.environments]
        if len(set(values)) != len(values):
            raise ValueError(f"Each environment needs its own {attribute}")
    production = [environment for environment in environments.environments if environment.is_production]
    if len(production) != 1:
        raise ValueError(f"Exactly one environment must own the Nessie branch {DEFAULT_BRANCH}")
    for environment in environments.environments:
        if environment.promoted_from is not None and environment.promoted_from not in names:
            raise ValueError(f"{environment.name} is promoted from {environment.promoted_from!r}, which is not an environment")
        if environment.name.startswith(environments.feature_prefix.rstrip("/")):
            raise ValueError(f"{environment.name}: environment names cannot start with the feature prefix")
    if environments.features_created_from not in names:
        raise ValueError(f"Features are created from {environments.features_created_from!r}, which is not an environment")


@lru_cache(maxsize=1)
def load_environments(path: Path = ENVIRONMENTS_FILE) -> Environments:
    with open(path, encoding="utf-8") as handle:
        return parse_environments(yaml.safe_load(handle))


def resolve(name: str) -> Environment:
    """An environment or feature by name (``main``, ``dev``, ``feature/orders-fix``)."""
    return load_environments().get(name)


def environments_dir() -> Path:
    """Where environment worktrees live for this process: the host sibling directory, or the container mount."""
    configured = os.getenv(ENVIRONMENTS_DIR_ENV_VAR, "").strip()
    return Path(configured) if configured else PROJECT_ROOT.parent / "novalake-environments"


def code_root(environment: Environment, fallback: Optional[Path] = None) -> Path:
    """The worktree of an environment's code. Production falls back to ``fallback`` (the project checkout)
    until its worktree exists; any other environment must have its worktree."""
    root = environments_dir() / environment.directory
    if (root / "core" / "config.py").is_file():
        return root
    if environment.is_production and fallback is not None:
        return fallback
    raise ValueError(
        f"No worktree for {environment.name} at {root}. On the host: python -m platform_ops.environments sync {environment.name}"
    )
