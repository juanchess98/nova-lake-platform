"""The operating framework as data (ADR-021) stays in step with the repository (no Spark).

governance/framework.yaml says which item type every file is, who decides changes to it, and what enforces the
rules. These tests fail when the repository and the framework drift apart.
"""

import ast
import fnmatch
import subprocess

import pytest

from core.config import PROJECT_ROOT
from core.governance import (
    FRAMEWORK_DOC,
    REVIEW,
    VERSION_BUMPS,
    change_policy,
    item_type_for,
    load_framework,
    normalize_path,
    render_framework_doc,
)

FRAMEWORK = load_framework()


def tracked_files():
    # Tracked files plus new ones not ignored, so a new file without an item type fails before it is committed.
    # The runtime containers have no git; the host and CI run these tests.
    try:
        result = subprocess.run(
            ["git", "ls-files", "--cached", "--others", "--exclude-standard"],
            cwd=PROJECT_ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
    except FileNotFoundError:
        pytest.skip("git is not installed here")
    if result.returncode != 0:
        pytest.skip("not a git checkout")
    return [path for path in result.stdout.splitlines() if (PROJECT_ROOT / path).exists()]


def test_every_tracked_file_has_an_item_type():
    unclassified = [path for path in tracked_files() if item_type_for(path, FRAMEWORK) is None]

    assert unclassified == [], "add these paths to an item type in governance/framework.yaml"


def test_every_pattern_matches_a_file_it_wins():
    # A pattern no file matches, or one an earlier item type always takes first, is dead and misleads readers.
    files = tracked_files()
    for item in FRAMEWORK.item_types:
        for pattern in item.paths:
            won = [path for path in files if fnmatch.fnmatchcase(path, pattern) and item_type_for(path, FRAMEWORK) is item]
            assert won, f"{item.id}: pattern {pattern!r} classifies no file"


def test_ids_levels_and_items_are_consistent():
    item_ids = [item.id for item in FRAMEWORK.item_types]
    change_ids = [change.id for change in FRAMEWORK.changes]
    assert len(item_ids) == len(set(item_ids)) and len(change_ids) == len(set(change_ids))
    assert list(FRAMEWORK.levels) == ["L0", "L1", "L2", "L3", "L4"]
    for item in FRAMEWORK.item_types:
        assert item.level in FRAMEWORK.levels and item.done and item.enforced_by, item.id
    for change in FRAMEWORK.changes:
        assert change.level in FRAMEWORK.levels, change.id
        assert change.version_bump in VERSION_BUMPS, change.id
        assert change.items and set(change.items) <= set(item_ids), change.id


def defined_names(path):
    tree = ast.parse((PROJECT_ROOT / path).read_text(encoding="utf-8"))
    return {node.name for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.ClassDef))}


def enforcement_refs():
    for item in FRAMEWORK.item_types:
        yield from ((item.id, ref) for ref in item.enforced_by)
    for change in FRAMEWORK.changes:
        yield from ((change.id, ref) for ref in change.enforced_by)


@pytest.mark.parametrize("owner,ref", list(enforcement_refs()), ids=lambda value: str(value))
def test_enforcement_points_at_something_real(owner, ref):
    # Enforce, expose, or label: every rule names a real test, script, or check, or says it is review guidance.
    if ref == REVIEW:
        return
    path, _, name = ref.partition("::")
    assert (PROJECT_ROOT / path).exists(), f"{owner}: {path} does not exist"
    if name:
        assert name in defined_names(path), f"{owner}: {path} defines no {name}"


@pytest.mark.parametrize("change", FRAMEWORK.changes, ids=lambda change: change.id)
def test_together_paths_exist(change):
    files = tracked_files()
    for path in change.together:
        pattern = path.replace("<entity>", "*").replace("<product>", "*").replace("<table>", "*")
        if pattern.endswith("/"):
            assert (PROJECT_ROOT / pattern).is_dir(), f"{change.id}: {path} is not a directory"
        else:
            assert any(fnmatch.fnmatchcase(file, pattern) for file in files), f"{change.id}: {path} matches no file"


def test_framework_doc_tables_are_generated_from_the_data():
    text = FRAMEWORK_DOC.read_text(encoding="utf-8")

    for section in ("levels", "item_catalog", "change_routing", "boundaries"):
        assert f"<!-- generated:{section} -->" in text
    assert render_framework_doc(text, FRAMEWORK) == text, "run python scripts/render_framework.py"


@pytest.mark.parametrize(
    "path,item",
    [
        ("metadata/definitions/daily_revenue.yaml", "product_definition"),
        ("metadata/datasets.yaml", "data_contract"),
        ("core/pipeline.py", "pipeline_registry"),
        ("core/jobs.py", "platform_runtime"),
        ("core/config.py", "configuration"),
        ("transformations/silver_to_gold/new_kpi.py", "data_product"),  # a new file is classified by pattern
        ("transformations/bronze_to_silver/common.py", "platform_runtime"),
        ("transformations/bronze_to_silver/orders_silver.py", "silver_job"),
        ("infra/spark/Dockerfile", "platform_technology"),
        ("data/raw/orders.csv", "raw_sample_data"),
        ("tests/test_contracts.py", "test"),
        (".\\platform_mcp\\tools.py", "read_tool"),
        ("/opt/novalake/platform_agent/tools.py", "branch_write_tool"),
    ],
)
def test_paths_resolve_to_their_item_type(path, item):
    assert item_type_for(path, FRAMEWORK).id == item


def test_change_policy_for_a_path_lists_the_changes_that_touch_it():
    policy = change_policy("transformations/silver_to_gold/daily_revenue.py", FRAMEWORK)

    assert policy["item"]["type"] == "data_product"
    assert policy["item"]["level"]["id"] == "L2"
    assert {"fix_job_logic", "change_kpi_meaning", "new_data_product"} <= {c["id"] for c in policy["changes"]}
    assert policy["boundaries"]


def test_change_policy_for_a_change_id():
    policy = change_policy("tighten_constraint", FRAMEWORK)

    assert policy["change"]["level"] == {
        "id": "L3", "name": "Contract", "who_decides": "The data owner",
        "recorded_in": "The contract version bump and the pull request",
    }  # fmt: skip
    assert policy["change"]["version_bump"] == "major"
    assert [item["type"] for item in policy["items"]] == ["data_contract"]


def test_change_policy_refuses_what_it_does_not_cover():
    with pytest.raises(ValueError, match="Change ids: fix_job_logic"):
        change_policy("somewhere/else.txt", FRAMEWORK)


def test_normalize_path_accepts_host_and_container_paths():
    assert normalize_path(str(PROJECT_ROOT / "core" / "jobs.py")) == "core/jobs.py"
    assert normalize_path("./core/jobs.py") == "core/jobs.py"
    assert normalize_path("/opt/novalake/core/jobs.py") == "core/jobs.py"
