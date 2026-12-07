"""Make every environment of ``governance/environments.yaml`` runnable (ADR-024).

Each long-lived environment needs its Nessie branch (created from production's branch when missing, never moved
when it exists) and its key in Dagster's dynamic partitions ``novalake_env``, the partitions every asset uses.
The Dagster daemon runs this at startup; it is idempotent. A service that is not up yet is retried, and a failure
is reported without stopping Dagster: the next start, or this command, completes it.

    python -m orchestration.bootstrap_environments
"""

import sys
import time
from typing import Callable, Iterable, List, Optional, Sequence

from core.catalog import NessieBranches
from core.environments import Environment, load_environments

PARTITIONS_NAME = "novalake_env"  # orchestration.assets.ENVIRONMENT_PARTITIONS (not imported: no Dagster graph here)


def ensure_branches(environments: Iterable[Environment], nessie: Optional[NessieBranches] = None) -> List[str]:
    """Create each environment's missing Nessie branch from production's; returns the created ones."""
    nessie = nessie or NessieBranches()
    environments = list(environments)
    production = next(environment for environment in environments if environment.is_production)
    existing = {branch.name for branch in nessie.list()}
    created = []
    for environment in environments:
        if environment.nessie_branch not in existing:
            nessie.create(environment.nessie_branch, source=production.nessie_branch)
            created.append(environment.nessie_branch)
    return created


def ensure_partitions(names: Sequence[str], instance=None) -> List[str]:
    """Add the missing environment keys to Dagster's dynamic partitions; returns the added ones."""
    if instance is None:
        from dagster import DagsterInstance

        instance = DagsterInstance.get()
    existing = set(instance.get_dynamic_partitions(PARTITIONS_NAME))
    missing = [name for name in names if name not in existing]
    if missing:
        instance.add_dynamic_partitions(PARTITIONS_NAME, missing)
    return missing


def with_retries(step: Callable[[], List[str]], attempts: int, delay_seconds: float) -> List[str]:
    for attempt in range(1, attempts + 1):
        try:
            return step()
        except Exception:  # noqa: BLE001 - Nessie or Postgres still starting
            if attempt == attempts:
                raise
            time.sleep(delay_seconds)
    return []


def main(argv: Optional[Sequence[str]] = None, attempts: int = 30, delay_seconds: float = 2.0) -> int:
    environments = load_environments().environments
    status = 0
    for label, step in (
        ("Nessie branches", lambda: ensure_branches(environments)),
        ("Dagster partitions", lambda: ensure_partitions([environment.name for environment in environments])),
    ):
        try:
            added = with_retries(step, attempts, delay_seconds)
            print(f"Environments: {label}: {', '.join(added) if added else 'all present'}")
        except Exception as error:  # noqa: BLE001 - reported; Dagster still starts
            print(f"Environments: {label} not ensured: {error}", file=sys.stderr)
            status = 1
    return status


if __name__ == "__main__":
    main()  # never fails the service's start
