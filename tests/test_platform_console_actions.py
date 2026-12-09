"""Console actions and the features page (ADR-024, Module 11 phase 6.2): the closed list of actions, their
confirmation and result pages, the operate tier that only launches ``novalake_ops``, and the features' facts."""

import html
import json

import pytest

from core import actions
from platform_console import environment, features, operate

RUN_ID = "abcdef12-0000-0000-0000-000000000000"
NOW = 1_000_000.0
HEAD = "c0ffee00" + "0" * 32


# --- The actions, as data -------------------------------------------------------------------------------------


def test_the_actions_are_the_six_of_adr_024():
    assert list(actions.ACTIONS) == [
        "create_feature", "run_pipeline", "open_promotion", "delete_feature", "delete_run_branch", "resume_cdc",
    ]
    assert {a.id for a in actions.ACTIONS.values() if a.irreversible} == {"delete_feature", "delete_run_branch"}


@pytest.mark.parametrize("action_id, params, message", [
    ("create_feature", {}, "needs name"),
    ("create_feature", {"name": "Bad Name"}, "Invalid feature name"),
    ("run_pipeline", {"env": "prod"}, "Unknown environment"),
    ("open_promotion", {"source": "main"}, "last environment"),
    ("delete_run_branch", {"branch": "main"}, "not a run branch"),
    ("drop_everything", {}, "Unknown action"),
])
def test_requests_the_platform_would_refuse_are_refused_before_confirmation(action_id, params, message):
    with pytest.raises(ValueError, match=message):
        actions.validate(action_id, params)


def test_requests_are_normalized_and_say_what_they_change():
    assert actions.validate("create_feature", {"name": " orders-fix "}) == {"name": "feature/orders-fix"}
    assert actions.validate("open_promotion", {"source": "feature/orders-fix"}) == {
        "source": "feature/orders-fix", "target": "dev"}
    assert actions.validate("open_promotion", {"source": "uat"})["target"] == "main"
    promotion = actions.changes("open_promotion", {"source": "feature/orders-fix"})
    assert promotion[0].startswith("Pushes the git branch feature/orders-fix")
    assert any("Nothing is merged" in line for line in promotion)
    assert not any("Pushes" in line for line in actions.changes("open_promotion", {"source": "dev"}))
    assert any("not recoverable" in line for line in actions.changes("delete_feature", {"name": "orders-fix"}))


def test_a_request_becomes_the_ops_run_config_and_tags():
    assert actions.run_config("run_pipeline", {"env": "dev"}) == {
        "ops": {"operate": {"config": {"action": "run_pipeline", "params": {"env": "dev"}}}}}
    assert actions.run_tags("delete_run_branch", {"branch": "run-1a2b3c4d"}) == {
        "novalake/action": "delete_run_branch", "novalake/target": "run-1a2b3c4d", "novalake/kind": "ops"}
    assert actions.run_tags("resume_cdc", {})["novalake/target"] == "cdc"


def test_the_ops_job_validates_its_config():
    pytest.importorskip("dagster")
    from platform_ops.definitions import defs

    job = defs.resolve_job_def(actions.OPS_JOB)
    assert job.tags[actions.KIND_TAG] == actions.OPS_KIND  # actions never wait behind a pipeline run
    assert job.run_config_schema.config_type.fields  # the request is the run's config


# --- The operate tier ------------------------------------------------------------------------------------------


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def read(self):
        return json.dumps(self.payload).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def graphql(responses):
    sent = []

    def opener(request):
        sent.append(json.loads(request.data))
        return FakeResponse({"data": responses.pop(0)})

    opener.sent = sent
    return opener


LOCATIONS_LOADED = {"workspaceOrError": {"__typename": "Workspace", "locationEntries": [
    {"name": "orchestration.definitions", "loadStatus": "LOADED", "locationOrLoadError": {"__typename": "RepositoryLocation"}},
    {"name": "novalake_ops", "loadStatus": "LOADED", "locationOrLoadError": {"__typename": "RepositoryLocation"}},
]}}
LOCATIONS_DOWN = {"workspaceOrError": {"__typename": "Workspace", "locationEntries": [
    {"name": "novalake_ops", "loadStatus": "LOADED", "locationOrLoadError": {"__typename": "PythonError", "message": "UNAVAILABLE"}},
]}}
REPOSITORIES = {"repositoriesOrError": {"__typename": "RepositoryConnection", "nodes": [
    {"name": "__repository__", "location": {"name": "orchestration.definitions"}, "pipelines": [{"name": "novalake_pipeline"}]},
    {"name": "__repository__", "location": {"name": "novalake_ops"}, "pipelines": [{"name": "novalake_ops"}]},
]}}


def test_the_operate_tier_launches_only_novalake_ops_with_the_request():
    opener = graphql([REPOSITORIES, {"launchRun": {"__typename": "LaunchRunSuccess", "run": {"runId": RUN_ID}}}])
    tier = operate.OperateTier("http://dagster/graphql", opener=opener)
    assert tier.request("run_pipeline", {"env": "dev"}) == RUN_ID

    params = opener.sent[1]["variables"]["executionParams"]
    assert params["selector"] == {"repositoryLocationName": "novalake_ops", "repositoryName": "__repository__",
                                  "jobName": "novalake_ops"}
    assert params["runConfigData"] == actions.run_config("run_pipeline", {"env": "dev"})
    tags = {tag["key"]: tag["value"] for tag in params["executionMetadata"]["tags"]}
    assert tags == {"novalake/action": "run_pipeline", "novalake/target": "dev", "novalake/kind": "ops"}
    with pytest.raises(ValueError):
        tier.request("run_pipeline", {"env": "prod"})  # refused before Dagster is asked


def test_a_stopped_ops_location_says_how_to_start_it():
    assert operate.OperateTier("http://d", opener=graphql([LOCATIONS_LOADED])).unavailable_reason() is None
    reason = operate.OperateTier("http://d", opener=graphql([LOCATIONS_DOWN])).unavailable_reason()
    assert "python -m platform_ops.server" in reason


def test_an_action_result_reads_its_run_tags():
    result = operate.action_result({
        "run_id": RUN_ID, "status": "SUCCESS", "step_failures": [],
        "tags": {"novalake/action": "open_promotion", "novalake/target": "dev", "novalake/result": "Opened",
                 "novalake/link": "https://github.com/example/repo/pull/7"},
    })
    assert (result.action.id, result.state, result.finished, result.link) == (
        "open_promotion", "ok", True, "https://github.com/example/repo/pull/7")
    running = operate.action_result({"run_id": RUN_ID, "status": "STARTED", "tags": {}})
    assert running.state == "running" and not running.finished and running.action is None


# --- Features -------------------------------------------------------------------------------------------------


def env_entry(name, kind="environment", run=None, **extra):
    return {"name": name, "kind": kind, "production": name == "main", "git_branch": name, "nessie_branch": name,
            "nessie_hash": "h", "promoted_from": {"uat": "dev", "main": "uat"}.get(name), "latest_run": run, **extra}


def run(status="SUCCESS", commit=HEAD, dirty="false", run_id=RUN_ID):
    tags = {"dagster/partition": "x"}
    if commit:
        tags.update({actions.COMMIT_TAG: commit, actions.DIRTY_TAG: dirty})
    return {"run_id": run_id, "status": status, "start_time": NOW - 120, "tags": tags}


LISTING = {
    "environments": [
        env_entry("main", run=run()),
        env_entry("uat"),
        env_entry("dev", run=run(commit="")),
        env_entry("feature/orders-fix", "feature", run=run(), created_from="dev", changed_tables=["novalake.silver.orders"]),
        env_entry("feature/wip", "feature", run=run(dirty="true"), created_from="dev", changed_tables=[]),
    ],
    "agent_workspaces": [{"id": "ws-1a2b3c4d", "owner": "agent", "git_branch": "agent/ws-1a2b3c4d", "latest_run": run()}],
}


def run_status(run_id):
    return {"failed_checks": [{"asset": "silver/orders", "check": "not_empty"}], "warning_checks": []}


def test_features_show_their_run_checks_diff_and_promotion():
    groups = features.rows(LISTING, run_status, now=NOW)
    assert [row.name for row in groups["environments"]] == ["uat", "dev"]  # production is not promoted anywhere
    assert [row.name for row in groups["features"]] == ["feature/orders-fix", "feature/wip"]
    fix = groups["features"][0]
    assert fix.changed_tables == ["novalake.silver.orders"] and fix.latest_run.failed_checks == ["silver/orders: not_empty"]
    assert fix.promotion.ready and fix.promotion.target == "dev" and HEAD[:8] in fix.promotion.text
    assert "head%3Afeature%2Forders-fix" in fix.promotion.pulls_url
    assert not groups["features"][1].promotion.ready and "uncommitted" in groups["features"][1].promotion.text
    uat, dev = groups["environments"]
    assert not uat.promotion.ready and "Run the pipeline" in uat.promotion.text  # no run yet
    assert not dev.promotion.ready and "no commit" in dev.promotion.text  # a scheduled or scripted run
    assert [(row.name, row.kind, row.git_branch) for row in groups["agents"]] == [("ws-1a2b3c4d", "agent", "agent/ws-1a2b3c4d")]


def test_a_failed_or_running_run_blocks_its_promotion():
    failed = features.promotion("feature/xy", features.latest_run(run(status="FAILURE"), now=NOW))
    assert (failed.state, failed.ready) == ("failed", False)
    running = features.promotion("feature/xy", features.latest_run(run(status="STARTED"), now=NOW))
    assert (running.state, running.ready) == ("idle", False)
    assert features.promotion("main", None) is None


def test_the_selector_lists_every_feature():
    current = environment.production()
    names = [option.name for option in environment.options(current, ["main", "dev", "feature/bb", "feature/aa", "run-1"])]
    assert names == ["main", "uat", "dev", "feature/aa", "feature/bb"]


# --- Pages ----------------------------------------------------------------------------------------------------

pytest.importorskip("starlette")
from starlette.testclient import TestClient  # noqa: E402

from platform_console.app import create_app  # noqa: E402


class FakeRead:
    def __init__(self, status=None):
        self.status = status or {"run_id": RUN_ID, "job": "novalake_ops", "status": "STARTED", "tags": {
            "novalake/action": "run_pipeline", "novalake/target": "dev"}, "step_failures": []}

    def list_branches(self):
        return {"branches": [{"name": n} for n in ("main", "dev", "uat", "feature/orders-fix", "feature/wip")]}

    def list_environments(self):
        return LISTING

    def get_run_status(self, run_id):
        if run_id == RUN_ID:
            return self.status
        return run_status(run_id)


class FakeOperator:
    def __init__(self, reason=None):
        self.reason = reason
        self.requests = []

    def unavailable_reason(self):
        return self.reason

    def request(self, action_id, params):
        actions.validate(action_id, params)
        self.requests.append((action_id, dict(params)))
        return RUN_ID


def client(operator=None, read=None):
    return TestClient(create_app(read=read or FakeRead(), check_services=lambda: [], operator=operator or FakeOperator()),
                      follow_redirects=False)


def test_the_confirmation_page_says_what_will_change_and_posts_the_request():
    operator = FakeOperator()
    page = client(operator).get("/actions/delete_feature?name=orders-fix")
    assert page.status_code == 200
    text = html.unescape(page.text)
    for line in actions.changes("delete_feature", {"name": "orders-fix"}):
        assert line in text
    assert "Cannot be undone" in text and 'method="post"' in page.text
    assert operator.requests == []  # showing the page changes nothing
    assert 'href="None"' not in page.text and "<li>Actions</li>" in page.text  # a crumb without a page is text


def test_an_action_is_requested_only_from_the_console_itself():
    operator = FakeOperator()
    app = client(operator)
    foreign = app.post("/actions/resume_cdc", headers={"origin": "http://evil.example"})
    assert foreign.status_code == 403 and operator.requests == []
    response = app.post("/actions/run_pipeline", data={"env": "dev"}, headers={"origin": "http://testserver"})
    assert response.status_code == 303 and response.headers["location"] == f"/runs/{RUN_ID}"
    assert operator.requests == [("run_pipeline", {"env": "dev"})]


def test_an_invalid_request_shows_its_form_and_requests_nothing():
    operator = FakeOperator()
    page = client(operator).get("/actions/create_feature")
    assert 'name="name"' in page.text and "Review the changes" in page.text
    bad = client(operator).get("/actions/create_feature?name=Bad Name")
    assert "Invalid feature name" in bad.text
    refused = client(operator).post("/actions/run_pipeline", data={"env": "prod"}, headers={"origin": "http://testserver"})
    assert refused.status_code == 400 and operator.requests == []
    assert client(operator).get("/actions/drop_everything").status_code == 404


def test_a_stopped_ops_location_disables_the_confirmation():
    page = client(FakeOperator("The novalake_ops code location is not running.")).get("/actions/resume_cdc")
    assert "Actions are unavailable" in page.text and 'method="post"' not in page.text


def test_an_action_run_shows_its_result_until_it_ends():
    running = client().get(f"/runs/{RUN_ID}").text
    assert "In progress" in running and f'hx-get="/panels/actions/{RUN_ID}"' in running
    done = FakeRead({"run_id": RUN_ID, "job": "novalake_ops", "status": "SUCCESS", "step_failures": [], "tags": {
        "novalake/action": "open_promotion", "novalake/target": "dev", "novalake/result": "Promotion opened",
        "novalake/link": "https://github.com/example/repo/pull/7"}})
    panel = client(read=done).get(f"/panels/actions/{RUN_ID}").text
    assert "Promotion opened" in panel and "pull/7" in panel and "hx-get" not in panel


def test_the_features_page_lists_features_environments_and_agents():
    body = client().get("/features").text
    for name in ("feature/orders-fix", "feature/wip", "uat", "dev", "ws-1a2b3c4d"):
        assert name in body
    assert "/actions/open_promotion?source=feature/orders-fix" in body
    assert "/actions/open_promotion?source=feature/wip" not in body  # not ready
    assert "/actions/delete_feature?name=feature/orders-fix" in body
    assert 'action="/actions/create_feature"' in body
    assert '<option value="feature/orders-fix"' in body  # features in the environment selector
