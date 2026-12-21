"""Environments (ADR-024): governance/environments.yaml and core/environments.py."""

import copy

import pytest
import yaml

from core import environments as envs
from core.config import CATALOG_URI, PROJECT_ROOT, catalog_uri

DOCUMENT = yaml.safe_load(envs.ENVIRONMENTS_FILE.read_text(encoding="utf-8"))


def test_the_platform_has_dev_uat_and_main():
    environments = envs.load_environments()
    assert environments.names() == ("main", "uat", "dev")
    assert environments.production().name == "main"
    assert [(e.name, e.promoted_from) for e in environments.environments] == [("main", "uat"), ("uat", "dev"), ("dev", None)]
    assert environments.features_created_from == "dev"


def test_schedule_starts_is_validated():
    # ADR-025: production's schedule runs by default; a schedule cannot start without a cron.
    assert [e.name for e in envs.load_environments().environments if e.schedule_running] == ["main"]
    document = yaml.safe_load(envs.ENVIRONMENTS_FILE.read_text(encoding="utf-8"))
    for value in ("always", "yes"):
        document["environments"][0]["schedule_starts"] = value
        with pytest.raises(ValueError, match="schedule_starts"):
            envs.parse_environments(document)
    document["environments"][0]["schedule_starts"] = "running"
    document["environments"][1]["schedule_starts"] = "running"  # uat has no cron
    with pytest.raises(ValueError, match="no schedule"):
        envs.parse_environments(document)


def test_only_production_has_a_schedule_and_each_environment_its_own_namespace():
    environments = envs.load_environments().environments
    assert [e.name for e in environments if e.schedule] == ["main"]
    assert envs.resolve("main").lineage_namespace == "novalake"  # unchanged for existing lineage
    assert len({e.lineage_namespace for e in environments}) == len(environments)


def test_a_feature_keeps_its_git_name_on_nessie():
    feature = envs.resolve("feature/orders-fix")
    assert (feature.git_branch, feature.nessie_branch) == ("feature/orders-fix", "feature/orders-fix")
    assert feature.is_feature and not feature.is_production
    assert feature.lineage_namespace == "novalake-feature-orders-fix"
    assert feature.directory == "feature--orders-fix"
    assert envs.load_environments().feature("orders-fix") == feature


@pytest.mark.parametrize("name", ["prod", "feature/", "feature/Orders", "feature/a/b", "run-1a2b3c4d", ""])
def test_unknown_environments_and_bad_feature_names_are_refused(name):
    with pytest.raises(ValueError):
        envs.resolve(name)


def test_branches_map_back_to_their_environment():
    environments = envs.load_environments()
    assert environments.of_branch("dev").name == "dev"
    assert environments.of_branch("feature/x1").name == "feature/x1"
    assert environments.of_branch("run-1a2b3c4d") is None


def _broken(change):
    document = copy.deepcopy(DOCUMENT)
    change(document)
    return document


@pytest.mark.parametrize(
    "change",
    [
        lambda d: d["environments"][1].update(nessie_branch="main"),  # two environments own main
        lambda d: d["environments"][0].update(nessie_branch="prod"),  # nobody owns main
        lambda d: d["environments"][2].update(lineage_namespace="novalake"),
        lambda d: d["environments"][0].update(promoted_from="qa"),
        lambda d: d["features"].update(created_from="qa"),
        lambda d: d.update(format=2),
        lambda d: d["environments"].append(dict(d["environments"][2], name="dev")),
    ],
)
def test_an_inconsistent_definition_is_refused(change):
    with pytest.raises(ValueError):
        envs.parse_environments(_broken(change))


def test_code_roots_are_worktrees_outside_the_project(tmp_path, monkeypatch):
    monkeypatch.setenv(envs.ENVIRONMENTS_DIR_ENV_VAR, str(tmp_path))
    main, dev = envs.resolve("main"), envs.resolve("dev")
    # Production falls back to the project checkout until its worktree exists; dev never does.
    assert envs.code_root(main, fallback=PROJECT_ROOT) == PROJECT_ROOT
    with pytest.raises(ValueError, match="platform_ops.environments sync dev"):
        envs.code_root(dev, fallback=PROJECT_ROOT)
    (tmp_path / "dev" / "core").mkdir(parents=True)
    (tmp_path / "dev" / "core" / "config.py").write_text("", encoding="utf-8")
    assert envs.code_root(dev) == tmp_path / "dev"


def test_catalog_uris_encode_the_ref():
    assert catalog_uri("main") == f"{CATALOG_URI}/main"
    assert catalog_uri("feature/orders-fix") == f"{CATALOG_URI}/feature%2Forders-fix"
