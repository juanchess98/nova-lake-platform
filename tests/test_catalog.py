"""Nessie branch client (write-audit-publish) against a fake Nessie API, and the DuckDB read path setup."""

import io
import json
import urllib.error

import pytest

from core.catalog import NO_ANCESTOR_HASH, NessieBranches, NessieError, run_branch_name
from core.duck import setup_statements

MAIN = {"type": "BRANCH", "name": "main", "hash": "aaa111"}
RUN = {"type": "BRANCH", "name": "run-1a2b3c4d", "hash": "bbb222"}


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeNessie:
    """Records requests and answers from a {(method, path): response} table."""

    def __init__(self, routes):
        self.routes = routes
        self.requests = []

    def __call__(self, request):
        path = request.full_url.removeprefix("http://nessie:19120/api/v2")
        body = json.loads(request.data) if request.data else None
        self.requests.append((request.get_method(), path, body))
        answer = self.routes[(request.get_method(), path)]
        if isinstance(answer, int):
            raise urllib.error.HTTPError(request.full_url, answer, "error", {}, io.BytesIO(b'{"message": "x"}'))
        return FakeResponse(json.dumps(answer).encode())


def client(routes):
    fake = FakeNessie(routes)
    return NessieBranches("http://nessie:19120/api/v2", opener=fake), fake


def test_run_branch_name_matches_the_dagster_run_id_prefix():
    assert run_branch_name("1a2b3c4d-0000-1111-2222-333344445555") == "run-1a2b3c4d"


def test_create_branches_from_the_current_main_hash():
    nessie, fake = client(
        {
            ("GET", "/trees/main"): {"reference": MAIN},
            ("POST", "/trees?name=run-1a2b3c4d&type=BRANCH"): {"reference": RUN},
        }
    )

    branch = nessie.create("run-1a2b3c4d")

    assert branch.name == "run-1a2b3c4d"
    assert fake.requests[-1] == ("POST", "/trees?name=run-1a2b3c4d&type=BRANCH", MAIN)


def test_ensure_reuses_a_branch_created_by_a_parallel_step():
    nessie, _ = client(
        {
            ("GET", "/trees/main"): {"reference": MAIN},
            ("POST", "/trees?name=run-1a2b3c4d&type=BRANCH"): 409,
            ("GET", "/trees/run-1a2b3c4d"): {"reference": RUN},
        }
    )

    assert nessie.ensure("run-1a2b3c4d").hash == "bbb222"


def test_ensure_raises_other_errors():
    nessie, _ = client({("GET", "/trees/main"): 404})

    with pytest.raises(NessieError) as error:
        nessie.ensure("run-1a2b3c4d")
    assert error.value.status == 404


def test_merge_pins_the_main_hash_it_read():
    # Pinning main@hash makes Nessie reject the merge if main moved, instead of publishing over unseen changes.
    nessie, fake = client(
        {
            ("GET", "/trees/run-1a2b3c4d"): {"reference": RUN},
            ("GET", "/trees/main"): {"reference": MAIN},
            ("POST", "/trees/main@aaa111/history/merge"): {"resultantTargetHash": "ccc333"},
        }
    )

    assert nessie.merge("run-1a2b3c4d") == "ccc333"
    method, path, body = fake.requests[-1]
    assert (method, path) == ("POST", "/trees/main@aaa111/history/merge")
    assert body["fromRefName"] == "run-1a2b3c4d" and body["fromHash"] == "bbb222"


def test_merge_into_a_new_catalog_fast_forwards_main():
    # Nessie cannot merge into a branch without commits ("No common ancestor"), which is main on a fresh install.
    empty_main = {"type": "BRANCH", "name": "main", "hash": NO_ANCESTOR_HASH}
    nessie, fake = client(
        {
            ("GET", "/trees/run-1a2b3c4d"): {"reference": RUN},
            ("GET", "/trees/main"): {"reference": empty_main},
            ("PUT", f"/trees/main@{NO_ANCESTOR_HASH}"): {"reference": {**MAIN, "hash": "bbb222"}},
        }
    )

    assert nessie.merge("run-1a2b3c4d") == "bbb222"
    assert fake.requests[-1] == ("PUT", f"/trees/main@{NO_ANCESTOR_HASH}", RUN)


def test_changed_tables_lists_tables_but_not_namespaces():
    table, namespace = {"type": "ICEBERG_TABLE"}, {"type": "NAMESPACE"}
    nessie, _ = client(
        {
            ("GET", "/trees/main/diff/run-1a2b3c4d"): {
                "diffs": [
                    {"key": {"elements": ["gold", "daily_revenue"]}, "from": table, "to": table},
                    {"key": {"elements": ["bronze", "orders"]}, "from": None, "to": table},
                    {"key": {"elements": ["gold"]}, "from": None, "to": namespace},
                ]
            }
        }
    )

    assert nessie.changed_tables("run-1a2b3c4d") == ["bronze.orders", "gold.daily_revenue"]


def test_delete_uses_the_branch_hash_and_never_deletes_main():
    nessie, fake = client(
        {("GET", "/trees/run-1a2b3c4d"): {"reference": RUN}, ("DELETE", "/trees/run-1a2b3c4d@bbb222"): {}}
    )

    nessie.delete("run-1a2b3c4d")

    assert fake.requests[-1][:2] == ("DELETE", "/trees/run-1a2b3c4d@bbb222")
    with pytest.raises(ValueError):
        nessie.delete("main")


def test_duckdb_attaches_the_catalog_read_only_at_the_requested_ref():
    secret, attach = setup_statements("run-1a2b3c4d")

    assert "TYPE s3" in secret and "URL_STYLE 'path'" in secret
    assert "ENDPOINT 'http://nessie:19120/iceberg/run-1a2b3c4d'" in attach
    assert attach.startswith("ATTACH 'novalake' AS novalake")
    assert "READ_ONLY" in attach
