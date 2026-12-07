"""Environment bootstrap (ADR-024): Nessie branches and Dagster partitions for every environment."""

import pytest

from core.catalog import Branch, NessieBranches
from core.environments import load_environments
from orchestration import bootstrap_environments as bootstrap


class FakeNessie:
    def __init__(self, names):
        self.branches = {name: Branch(name, "h") for name in names}
        self.created = []

    def list(self):
        return list(self.branches.values())

    def create(self, name, source):
        assert source in self.branches
        self.created.append((name, source))
        self.branches[name] = Branch(name, "h")


class FakeInstance:
    def __init__(self, keys):
        self.keys = list(keys)

    def get_dynamic_partitions(self, name):
        assert name == bootstrap.PARTITIONS_NAME
        return list(self.keys)

    def add_dynamic_partitions(self, name, keys):
        self.keys.extend(keys)


def test_missing_environment_branches_are_created_from_production_once():
    nessie = FakeNessie(["main", "run-1a2b3c4d"])
    environments = load_environments().environments
    assert bootstrap.ensure_branches(environments, nessie) == ["uat", "dev"]
    assert nessie.created == [("uat", "main"), ("dev", "main")]
    assert bootstrap.ensure_branches(environments, nessie) == []  # existing branches are never moved


def test_missing_partitions_are_added():
    instance = FakeInstance(["main"])
    assert bootstrap.ensure_partitions(["main", "uat", "dev"], instance) == ["uat", "dev"]
    assert bootstrap.ensure_partitions(["main", "uat", "dev"], instance) == []
    assert bootstrap.PARTITIONS_NAME == pytest.importorskip("orchestration.assets").ENVIRONMENT_PARTITIONS.name


def test_environment_branches_cannot_be_deleted():
    nessie = NessieBranches(opener=lambda request: pytest.fail("no request expected"))
    for name in ("main", "dev", "uat"):
        with pytest.raises(ValueError, match="Refusing"):
            nessie.delete(name)
