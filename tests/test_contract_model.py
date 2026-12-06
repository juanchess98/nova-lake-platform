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
    definition_violations,
    load_contract,
    load_definitions,
    parse_contract,
    parse_definition,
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
        document["entities"]["orders"]["freshness"] = {"warn_after_hours": 1, "fail_after_hours": 2}

    assert version_violations(load_contract(), contract_with(edit)) == []


def column(document, entity, name):
    return next(c for c in document["entities"][entity]["columns"] if c["name"] == name)


def bump(entity, version):
    def apply(document):
        document["entities"][entity]["version"] = version

    return apply


# ADR-021: a tightened constraint sends rows that passed before to quarantine (breaking, major); a relaxed one
# lets more rows through (additive, minor). Every change below is on orders.
TIGHTENED = {
    "fewer_allowed_values": lambda d: column(d, "orders", "order_status")["allowed_values"].remove("pending"),
    "new_allowed_values": lambda d: column(d, "orders", "payment_method").update(allowed_values=["credit_card"]),
    "changed_pattern": lambda d: column(d, "orders", "order_id").update(pattern=r"^ORD\d{9}$"),
    "new_pattern": lambda d: column(d, "orders", "payment_method").update(pattern="^[a-z_]+$"),
    "higher_minimum": lambda d: column(d, "orders", "tax_amount").update(minimum=1),
    "new_maximum": lambda d: column(d, "orders", "tax_amount").update(maximum=1000),
}
RELAXED = {
    "more_allowed_values": lambda d: column(d, "orders", "order_status")["allowed_values"].append("refunded"),
    "removed_allowed_values": lambda d: column(d, "orders", "order_status").pop("allowed_values"),
    "removed_pattern": lambda d: column(d, "orders", "order_id").pop("pattern"),
    "lower_minimum": lambda d: column(d, "orders", "tax_amount").update(minimum=-1),
    "removed_minimum": lambda d: column(d, "orders", "tax_amount").pop("minimum"),
}


def changed_and_bumped(change, version):
    def apply(document):
        change(document)
        bump("orders", version)(document)

    return apply


@pytest.mark.parametrize("change", TIGHTENED.values(), ids=TIGHTENED.keys())
def test_tightened_constraints_need_a_major_bump(change):
    violations = version_violations(load_contract(), contract_with(change))

    assert len(violations) == 1 and "orders: breaking change" in violations[0], violations
    assert version_violations(load_contract(), contract_with(changed_and_bumped(change, "1.1.0"))) != []
    assert version_violations(load_contract(), contract_with(changed_and_bumped(change, "2.0.0"))) == []


@pytest.mark.parametrize("change", RELAXED.values(), ids=RELAXED.keys())
def test_relaxed_constraints_need_a_minor_bump(change):
    violations = version_violations(load_contract(), contract_with(change))

    assert len(violations) == 1 and "orders: additive change" in violations[0], violations
    assert version_violations(load_contract(), contract_with(changed_and_bumped(change, "1.1.0"))) == []


def test_foreign_keys_version_like_constraints():
    # An added foreign key quarantines rows without a match (unknown_<entity>); a removed one lets them through.
    without_key = contract_with(lambda d: d["entities"]["shipments"]["foreign_keys"].clear())

    added = version_violations(without_key, load_contract())
    removed = version_violations(load_contract(), without_key)

    assert len(added) == 1 and "shipments: breaking change (foreign key order_id -> orders.order_id added)" in added[0]
    assert len(removed) == 1 and "shipments: additive change" in removed[0]


# ADR-021: the pinned meaning of a product (metadata/definitions) changes only with a major version bump.
DEFINITIONS = load_definitions()


def with_product_version(product, version):
    return contract_with(lambda d: d["data_products"][product].update(version=version))


def definitions_with(change):
    definitions = copy.deepcopy(DEFINITIONS)
    change(definitions)
    return definitions


def test_unchanged_definitions_have_no_violations():
    assert definition_violations(load_contract(), load_contract(), DEFINITIONS, DEFINITIONS) == []


@pytest.mark.parametrize(
    "change",
    [
        lambda d: d["daily_revenue"]["completed_orders_per_day_and_currency"]["expected"][0].update(order_count="3"),
        lambda d: d["daily_revenue"]["completed_orders_per_day_and_currency"]["inputs"]["orders"].pop(),
        lambda d: d["daily_revenue"].pop("completed_orders_per_day_and_currency"),
        lambda d: d.pop("daily_revenue"),
    ],
    ids=["changed_expected_row", "changed_input", "removed_case", "removed_definition"],
)
def test_changed_meaning_needs_a_major_bump(change):
    changed = definitions_with(change)

    violations = definition_violations(load_contract(), load_contract(), DEFINITIONS, changed)
    assert len(violations) == 1 and violations[0].startswith("daily_revenue: pinned meaning changed")
    minor = with_product_version("daily_revenue", "1.1.0")
    assert definition_violations(load_contract(), minor, DEFINITIONS, changed) != []
    major = with_product_version("daily_revenue", "2.0.0")
    assert definition_violations(load_contract(), major, DEFINITIONS, changed) == []


def test_added_cases_and_reworded_descriptions_need_no_bump():
    def add(definitions):
        definitions["daily_revenue"]["empty_input"] = {"inputs": {}, "expected": []}

    assert definition_violations(load_contract(), load_contract(), DEFINITIONS, definitions_with(add)) == []
    # Descriptions are not part of the parsed definition, and neither is row order.
    text = (CONTRACT_PATH.parent / "definitions" / "daily_revenue.yaml").read_text(encoding="utf-8")
    document = yaml.safe_load(text)
    case = document["cases"]["completed_orders_per_day_and_currency"]
    case["description"] = "Reworded."
    case["expected"].reverse()
    assert parse_definition(document)[1] == DEFINITIONS["daily_revenue"]


# ADR-022: the dimensional model in the contract.


def test_model_relationships_follow_the_entity_foreign_keys():
    # Each entity foreign key appears between the model tables built from the two entities.
    contract = load_contract()
    for entity, dataset in contract.entities.items():
        table = contract.model_table_built_from(entity)
        assert table is not None, f"no model table is built from {entity}"
        relationships = {(key.column, key.entity, key.ref_column) for key in table.foreign_keys}
        for key in dataset.foreign_keys:
            referenced = contract.model_table_built_from(key.entity)
            assert (key.column, referenced.name, key.ref_column) in relationships, (table.name, key)


def test_model_relationships_point_at_model_keys_and_facts_reach_the_calendar():
    model = load_contract().model
    for name, table in model.items():
        assert table.role in ("fact", "dimension")
        for key in table.foreign_keys:
            assert key.entity in model and model[key.entity].key == (key.ref_column,), (name, key)
            assert key.column in table.schema, (name, key)
        if table.role == "fact":
            assert any(key.entity == "dim_date" for key in table.foreign_keys), name
        else:
            assert table.foreign_keys == (), f"{name}: dimensions reference nothing (a star, not a snowflake)"


def test_model_changes_are_versioned_like_products():
    dropped = contract_with(lambda d: d["model"]["fct_orders"]["columns"].pop())
    assert any(v.startswith("fct_orders: breaking change") for v in version_violations(load_contract(), dropped))
    unlinked = contract_with(lambda d: d["model"]["fct_payments"]["relationships"].pop())
    assert any(v.startswith("fct_payments: additive change") for v in version_violations(load_contract(), unlinked))
    regrouped = contract_with(lambda d: d["model"]["dim_date"].update(role="fact"))
    assert any(v.startswith("dim_date: breaking change") for v in version_violations(load_contract(), regrouped))


def test_model_definitions_change_only_with_a_major_bump():
    case = "delivery_hours_only_once_delivered"
    changed = definitions_with(lambda d: d["fct_shipments"][case]["expected"][0].update(delivery_hours="26"))

    violations = definition_violations(load_contract(), load_contract(), DEFINITIONS, changed)
    assert len(violations) == 1 and violations[0].startswith("fct_shipments: pinned meaning changed")
    major = contract_with(lambda d: d["model"]["fct_shipments"].update(version="2.0.0"))
    assert definition_violations(load_contract(), major, DEFINITIONS, changed) == []


def test_a_model_table_needs_a_valid_role():
    with pytest.raises(ValueError, match="role"):
        contract_with(lambda d: d["model"]["dim_date"].update(role="bridge"))
