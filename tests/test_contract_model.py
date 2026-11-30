"""The data contract model: generated rule names, and which contract changes need a version bump (no Spark)."""

import copy

import pytest
import yaml

from core.contracts import (
    ALLOWED_VALUES,
    CONTRACT_PATH,
    NOT_NULL,
    PATTERN,
    RANGE,
    Column,
    load_contract,
    parse_contract,
    version_violations,
)

DOCUMENT = yaml.safe_load(CONTRACT_PATH.read_text(encoding="utf-8"))


def contract_with(change):
    document = copy.deepcopy(DOCUMENT)
    change(document)
    return parse_contract(document)


def orders_columns(document):
    return document["entities"]["orders"]["columns"]


def test_rule_names_follow_the_silver_conventions():
    rules = lambda **kwargs: [(r.name, r.kind) for r in Column("x", "string", False, **kwargs).rules()]  # noqa: E731

    assert rules(pattern="^X$") == [("invalid_x", PATTERN)]
    assert rules(allowed_values=("a",)) == [("invalid_x", ALLOWED_VALUES)]
    assert rules(minimum=0) == [("negative_x", RANGE)]
    assert rules(exclusive_minimum=0) == [("non_positive_x", RANGE)]
    assert rules(minimum=1, maximum=5) == [("x_out_of_range", RANGE)]
    assert rules() == [("missing_x", NOT_NULL)]
    # A nullable column without constraints has no rule; value rules already reject NULL.
    assert Column("x", "string", True).rules() == []


def test_generated_rules_are_unique_per_entity_and_keep_existing_names():
    contract = load_contract()
    for dataset in contract.entities.values():
        names = [rule.name for rule in dataset.column_rules()]
        assert len(names) == len(set(names)), dataset.name

    orders = {rule.name for rule in contract.entities["orders"].column_rules()}
    assert {"invalid_order_id", "invalid_order_status", "negative_tax_amount", "invalid_currency"} <= orders


def test_foreign_keys_name_their_reference_rule():
    keys = {fk.rule_name for fk in load_contract().entities["order_items"].foreign_keys}

    assert keys == {"unknown_order", "unknown_product"}


def test_freshness_and_owner_defaults_apply():
    dataset = load_contract().dataset("daily_revenue")

    assert dataset.owner == DOCUMENT["owner"]
    assert dataset.freshness.fail_after_hours == DOCUMENT["defaults"]["freshness"]["fail_after_hours"]


def test_unchanged_contract_has_no_violations():
    assert version_violations(load_contract(), load_contract()) == []


def test_documentation_changes_need_no_version_bump():
    def edit(document):
        document["entities"]["orders"]["description"] = "Reworded."
        orders_columns(document)[3]["allowed_values"].append("refunded")

    assert version_violations(load_contract(), contract_with(edit)) == []


@pytest.mark.parametrize(
    "change",
    [
        lambda d: orders_columns(d).pop(),  # removed column
        lambda d: orders_columns(d)[5].update(type="decimal(14,2)"),  # changed type
        lambda d: orders_columns(d)[0].update(nullable=True),  # changed nullability
        lambda d: d["data_products"]["daily_revenue"].update(grain=["order_date"]),  # changed grain
    ],
    ids=["removed_column", "changed_type", "changed_nullability", "changed_grain"],
)
def test_breaking_changes_need_a_major_bump(change):
    changed = contract_with(change)
    assert any("needs a major version bump" in v for v in version_violations(load_contract(), changed))

    def change_and_bump(document):
        change(document)
        for section in ("entities", "data_products"):
            for spec in document[section].values():
                spec["version"] = "2.0.0"

    assert version_violations(load_contract(), contract_with(change_and_bump)) == []


def test_added_column_needs_a_minor_bump():
    def add(document):
        orders_columns(document).append({"name": "channel", "type": "string", "nullable": True})

    def add_and_bump(document):
        add(document)
        document["entities"]["orders"]["version"] = "1.1.0"

    assert any("minor version bump" in v for v in version_violations(load_contract(), contract_with(add)))
    assert version_violations(load_contract(), contract_with(add_and_bump)) == []


def test_removing_a_dataset_is_rejected():
    changed = contract_with(lambda d: d["data_products"].pop("top_products"))

    assert any("top_products: removed" in v for v in version_violations(load_contract(), changed))
