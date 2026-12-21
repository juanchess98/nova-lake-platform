"""Environment worktrees on the host (platform_ops, ADR-024), on a throwaway git repository."""

import shutil
import subprocess

import pytest

from core.environments import load_environments
from platform_ops.environments import EnvironmentWorktrees, OperationError

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")


def git(*args, cwd):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args], cwd=cwd, check=True,
                   capture_output=True)


def commit(repo, name, text):
    (repo / name).write_text(text, encoding="utf-8")
    git("add", name, cwd=repo)
    git("commit", "-q", "-m", name, cwd=repo)


@pytest.fixture
def repo(tmp_path):
    repo = tmp_path / "project"
    (repo / "core").mkdir(parents=True)
    git("init", "-q", "-b", "main", str(repo), cwd=tmp_path)
    commit(repo, "core/config.py", "# config\n")
    return repo


@pytest.fixture
def worktrees(repo, tmp_path):
    return EnvironmentWorktrees(repo=repo, root=tmp_path / "envs", environments=load_environments())


def test_init_creates_missing_branches_from_production_and_worktrees(worktrees):
    assert worktrees.create_missing_branches() == ["uat", "dev"]
    states = [worktrees.sync(environment) for environment in worktrees.environments.environments]
    assert all(state.current for state in states)
    assert {state.commit for state in states} == {states[0].source_commit}
    assert (worktrees.root / "dev" / "core" / "config.py").is_file()
    assert worktrees.create_missing_branches() == []  # idempotent


def test_sync_follows_the_branch_and_leaves_the_project_checkout_alone(worktrees, repo):
    worktrees.create_missing_branches()
    dev = worktrees.environments.get("dev")
    worktrees.sync(dev)
    git("checkout", "-q", "dev", cwd=repo)  # the same branch stays checked out in the project
    commit(repo, "core/new.py", "x = 1\n")
    assert not worktrees.state(dev).current
    state = worktrees.sync(dev)
    assert state.current and (state.path / "core" / "new.py").is_file()
    assert not (worktrees.path(worktrees.environments.get("main")) / "core" / "new.py").exists()


def test_a_worktree_with_local_changes_is_not_moved(worktrees):
    worktrees.create_missing_branches()
    dev = worktrees.environments.get("dev")
    state = worktrees.sync(dev)
    (state.path / "core" / "config.py").write_text("# edited\n", encoding="utf-8")
    with pytest.raises(OperationError, match="local changes"):
        worktrees.sync(dev)


def test_an_environment_without_a_branch_says_how_to_create_it(worktrees):
    with pytest.raises(OperationError, match="platform_ops.environments init"):
        worktrees.sync(worktrees.environments.get("uat"))
    worktrees.fetch()  # no remote: nothing to fetch, and no error


# --- Console actions on the host (phase 6.2) --------------------------------------------------------------

from core import actions  # noqa: E402
from core.catalog import Branch  # noqa: E402
from core.cdc import ConnectorStatus  # noqa: E402
from platform_ops import server  # noqa: E402
from platform_ops.operations import Operations  # noqa: E402


class FakeNessie:
    def __init__(self, branches=("main", "dev", "uat")):
        self.branches = list(branches)
        self.calls = []

    def list(self):
        return [Branch(name, "h") for name in self.branches]

    def create(self, name, source="main"):
        self.calls.append(("create", name, source))
        self.branches.append(name)

    def delete(self, name):
        self.calls.append(("delete", name))
        self.branches.remove(name)


class FakeDagster:
    def __init__(self, runs=()):
        self._runs = list(runs)
        self.launched = []
        self.reloaded = []

    def runs(self, limit=10, job="", tags=None, run_ids=None):
        return [
            run for run in self._runs
            if (not job or run["job"] == job) and all(run["tags"].get(k) == v for k, v in (tags or {}).items())
        ][:limit]

    def launch_run(self, job, tags=None, partition="main"):
        self.launched.append((job, tags, partition))
        return "abcdef12-0000-0000-0000-000000000000"

    def reload_location(self, name):
        self.reloaded.append(name)


class FakePartitions:
    def __init__(self):
        self.keys = set()

    def add_dynamic_partitions(self, name, keys):
        self.keys |= set(keys)

    def has_dynamic_partition(self, name, key):
        return key in self.keys

    def delete_dynamic_partition(self, name, key):
        self.keys.discard(key)


class FakeConnect:
    def __init__(self, state="PAUSED"):
        self.state = state

    def status(self):
        return ConnectorStatus("novalake-ops", self.state)

    def resume(self):
        self.state = "RUNNING"


@pytest.fixture
def remote_repo(repo, tmp_path):
    """The project with an origin (a bare repository) that has main, uat, and dev."""
    origin = tmp_path / "origin.git"
    git("init", "-q", "--bare", "-b", "main", str(origin), cwd=tmp_path)
    git("remote", "add", "origin", str(origin), cwd=repo)
    for branch in ("dev", "uat"):
        git("branch", branch, cwd=repo)
    git("push", "-q", "origin", "main", "dev", "uat", cwd=repo)
    git("fetch", "-q", "origin", cwd=repo)
    return repo


def make_operations(worktrees, nessie=None, dagster=None, gh=None, connect=None):
    return Operations(
        worktrees=worktrees, nessie=nessie or FakeNessie(), dagster=dagster or FakeDagster(),
        connect=connect or FakeConnect(), partitions=FakePartitions(), gh=gh or (lambda *args: ""),
        environments=worktrees.environments, log=lambda message: None,
    )


def pipeline_run(env, commit, status="SUCCESS", dirty="false", run_id="12345678-0000-0000-0000-000000000000"):
    return {"run_id": run_id, "job": "novalake_pipeline", "status": status,
            "tags": {"dagster/partition": env, actions.COMMIT_TAG: commit, actions.DIRTY_TAG: dirty}}


def test_a_feature_gets_a_worktree_on_its_branch_a_nessie_branch_and_a_partition(worktrees, remote_repo):
    operations = make_operations(worktrees)
    outcome = operations.execute("create_feature", {"name": "orders-fix"})

    path = worktrees.root / "feature--orders-fix"
    assert (path / "core" / "config.py").is_file()
    assert worktrees.git("rev-parse", "--abbrev-ref", "HEAD", cwd=path) == "feature/orders-fix"  # not detached
    assert operations.nessie.calls == [("create", "feature/orders-fix", "dev")]
    assert operations.partitions.keys == {"feature/orders-fix"}
    assert "feature/orders-fix" in outcome.summary
    with pytest.raises(OperationError, match="already exists"):
        operations.execute("create_feature", {"name": "orders-fix"})


def test_a_pipeline_run_records_the_commit_it_runs(worktrees, remote_repo):
    dagster = FakeDagster()
    operations = make_operations(worktrees, dagster=dagster)
    operations.execute("create_feature", {"name": "orders-fix"})
    path = worktrees.root / "feature--orders-fix"
    (path / "core" / "config.py").write_text("# edited\n", encoding="utf-8")

    outcome = operations.execute("run_pipeline", {"env": "feature/orders-fix"})
    job, tags, partition = dagster.launched[0]
    assert (job, partition) == ("novalake_pipeline", "feature/orders-fix")
    assert tags[actions.COMMIT_TAG] == worktrees.commit(path) and tags[actions.DIRTY_TAG] == "true"
    assert outcome.run_id and "uncommitted" in outcome.summary


def test_an_environment_run_moves_its_worktree_and_main_reloads_dagster(worktrees, remote_repo):
    dagster = FakeDagster()
    operations = make_operations(worktrees, dagster=dagster)
    operations.execute("run_pipeline", {"env": "main"})
    assert (worktrees.root / "main" / "core" / "config.py").is_file()
    assert dagster.reloaded == ["orchestration.definitions"]  # Dagster's location loads main's worktree
    operations.execute("run_pipeline", {"env": "main"})
    assert dagster.reloaded == ["orchestration.definitions"]  # unchanged commit: no reload
    busy = FakeDagster([pipeline_run("dev", "x", status="STARTED")])
    with pytest.raises(OperationError, match="in progress"):
        make_operations(worktrees, dagster=busy).execute("run_pipeline", {"env": "dev"})


def test_a_promotion_needs_a_passing_run_at_the_commit_and_never_merges(worktrees, remote_repo):
    calls = []

    def gh(*args):
        calls.append(args)
        return "" if args[2] == "list" else "https://github.com/example/repo/pull/7"

    operations = make_operations(worktrees, gh=gh)
    operations.execute("create_feature", {"name": "orders-fix"})
    path = worktrees.root / "feature--orders-fix"
    commit(path, "core/fix.py", "fixed = True\n")
    head = worktrees.commit(path)

    with pytest.raises(OperationError, match="no pipeline run"):
        operations.execute("open_promotion", {"source": "feature/orders-fix"})
    operations._dagster = FakeDagster([pipeline_run("feature/orders-fix", "0" * 40)])
    with pytest.raises(OperationError, match="not " + head[:8]):
        operations.execute("open_promotion", {"source": "feature/orders-fix"})
    operations._dagster = FakeDagster([pipeline_run("feature/orders-fix", head, dirty="true")])
    with pytest.raises(OperationError, match="uncommitted"):
        operations.execute("open_promotion", {"source": "feature/orders-fix"})
    operations._dagster = FakeDagster([pipeline_run("feature/orders-fix", head, status="FAILURE")])
    with pytest.raises(OperationError, match="FAILURE"):
        operations.execute("open_promotion", {"source": "feature/orders-fix"})
    assert calls == []  # nothing pushed or opened while refused

    operations._dagster = FakeDagster([pipeline_run("feature/orders-fix", head)])
    outcome = operations.execute("open_promotion", {"source": "feature/orders-fix"})
    assert outcome.link == "https://github.com/example/repo/pull/7"
    assert worktrees.git("ls-remote", "origin", "refs/heads/feature/orders-fix")  # pushed
    create = calls[-1]
    assert create[:2] == ("gh", "pr") and create[2] == "create"
    assert create[create.index("--head") + 1] == "feature/orders-fix" and create[create.index("--base") + 1] == "dev"
    assert [call[2] for call in calls] == ["list", "create"]  # gh pr list, gh pr create: never gh pr merge


def test_an_open_promotion_is_shown_instead_of_a_second_one(worktrees, remote_repo):
    head = worktrees.git("rev-parse", "refs/remotes/origin/dev")
    calls = []

    def gh(*args):
        calls.append(args)
        return "https://github.com/example/repo/pull/3"

    operations = make_operations(worktrees, dagster=FakeDagster([pipeline_run("dev", head)]), gh=gh)
    outcome = operations.execute("open_promotion", {"source": "dev"})
    assert outcome.link.endswith("/pull/3") and [call[2] for call in calls] == ["list"]
    assert actions.validate("open_promotion", {"source": "dev"})["target"] == "uat"
    with pytest.raises(ValueError, match="last environment"):
        operations.execute("open_promotion", {"source": "main"})


def test_deleting_a_feature_keeps_unmerged_work_and_refuses_uncommitted_changes(worktrees, remote_repo):
    operations = make_operations(worktrees)
    operations.execute("create_feature", {"name": "orders-fix"})
    path = worktrees.root / "feature--orders-fix"
    commit(path, "core/fix.py", "fixed = True\n")
    (path / "core" / "fix.py").write_text("fixed = False\n", encoding="utf-8")
    with pytest.raises(OperationError, match="uncommitted"):
        operations.execute("delete_feature", {"name": "orders-fix"})
    assert "feature/orders-fix" in operations.nessie.branches  # nothing deleted

    git("checkout", "--", "core/fix.py", cwd=path)
    outcome = operations.execute("delete_feature", {"name": "orders-fix"})
    assert not path.exists() and "feature/orders-fix" not in operations.nessie.branches
    assert worktrees.local_branch_exists("feature/orders-fix")  # not merged: the work is kept
    assert any("Kept the git branch" in line for line in outcome.done)
    assert operations.partitions.keys == set()


def test_deleting_a_merged_feature_deletes_its_branch(worktrees, remote_repo):
    operations = make_operations(worktrees)
    operations.execute("create_feature", {"name": "done"})
    operations.execute("delete_feature", {"name": "done"})  # no commit of its own: merged into origin/dev
    assert not worktrees.local_branch_exists("feature/done")


def test_run_branches_are_deleted_only_when_no_run_uses_them(worktrees):
    nessie = FakeNessie(["main", "run-1a2b3c4d"])
    busy = FakeDagster([{"run_id": "1a2b3c4d-0000", "job": "novalake_pipeline", "status": "STARTED", "tags": {}}])
    with pytest.raises(OperationError, match="still uses"):
        make_operations(worktrees, nessie=nessie, dagster=busy).execute("delete_run_branch", {"branch": "run-1a2b3c4d"})
    make_operations(worktrees, nessie=nessie).execute("delete_run_branch", {"branch": "run-1a2b3c4d"})
    assert nessie.branches == ["main"]
    with pytest.raises(ValueError, match="not a run branch"):
        actions.validate("delete_run_branch", {"branch": "dev"})


def test_resume_cdc_reports_the_connector_before_and_after(worktrees):
    outcome = make_operations(worktrees, connect=FakeConnect("PAUSED")).execute("resume_cdc", {})
    assert "PAUSED -> RUNNING" in outcome.summary
    with pytest.raises(OperationError, match="cdc-setup"):
        make_operations(worktrees, connect=FakeConnect("MISSING")).execute("resume_cdc", {})


def test_the_ops_server_reaches_dagster_storage_at_the_published_port(tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text("# local\nPOSTGRES_USER=novalake\nPOSTGRES_PASSWORD='secret'\nNOVALAKE_POSTGRES_HOST_PORT=55432\n"
                        "NOVALAKE_NESSIE_API_URI=http://nessie:19120/api/v2\n", encoding="utf-8")
    env = server.server_environment({"PATH": "x"}, server.read_env_file(env_file), home=tmp_path / "home")
    assert env["POSTGRES_PASSWORD"] == "secret"
    assert (env["NOVALAKE_DAGSTER_PG_HOST"], env["NOVALAKE_DAGSTER_PG_PORT"]) == ("127.0.0.1", "55432")
    assert env["NOVALAKE_NESSIE_API_URI"] == "http://localhost:19120/api/v2"  # .env's Docker names do not apply
    assert env["DAGSTER_HOME"] == str(tmp_path / "home")
    with pytest.raises(ValueError, match="POSTGRES_USER"):
        server.server_environment({}, {})
    home = server.prepare_home(tmp_path / "home")
    assert (home / "dagster.yaml").read_text(encoding="utf-8") == server.INSTANCE_FILE.read_text(encoding="utf-8")
    command = server.command("127.0.0.1", 4266)
    assert command[command.index("-m", 2) + 1] == "platform_ops.definitions" and "novalake_ops" in command


def test_a_locked_worktree_is_retried_and_a_half_removed_one_finished(worktrees, remote_repo, monkeypatch):
    operations = make_operations(worktrees)
    operations.execute("create_feature", {"name": "locked"})
    feature = worktrees.environments.feature("locked")
    real_git, failures = worktrees._git, []

    def flaky_git(*args, cwd):
        if args[:2] == ("worktree", "remove") and len(failures) < 2:
            failures.append(args)
            raise OperationError("Permission denied")
        return real_git(*args, cwd=cwd)

    worktrees._git = flaky_git
    worktrees.remove_feature(feature, delay_seconds=0)
    assert len(failures) == 2 and not worktrees.path(feature).exists()

    leftover = worktrees.path(feature)  # files git no longer lists (a removal stopped halfway)
    (leftover / "core").mkdir(parents=True)
    worktrees.remove_feature(feature, delay_seconds=0)
    assert not leftover.exists()


def test_a_git_branch_that_is_not_a_platform_feature_is_never_deleted(worktrees, remote_repo):
    # People name their own branches feature/<x> too: only a feature with a Nessie branch can be deleted.
    git("branch", "feature/my-work", cwd=remote_repo)
    with pytest.raises(OperationError, match="not a platform feature"):
        make_operations(worktrees).execute("delete_feature", {"name": "my-work"})
    assert worktrees.local_branch_exists("feature/my-work")


def test_start_leaves_a_server_that_already_serves_the_port_alone(monkeypatch, capsys):
    # ADR-025: run_job up starts the server only when nothing serves its port (a person may run their own).
    monkeypatch.setattr(server, "serving", lambda port, host=server.DEFAULT_BIND: True)
    monkeypatch.setattr(server, "reload_in_dagster", lambda url=server.DAGSTER_GRAPHQL: True)
    monkeypatch.setattr(server.subprocess, "Popen", lambda *a, **k: pytest.fail("must not start a second server"))
    assert server.start(4266, "127.0.0.1") == 0
    assert "already serving" in capsys.readouterr().out


def test_stop_stops_only_the_server_start_launched(tmp_path, monkeypatch):
    pid_file = tmp_path / "server.pid"
    killed = []
    monkeypatch.setattr(server.subprocess, "run", lambda args, **k: killed.append(args))
    monkeypatch.setattr(server.os, "killpg", lambda *a: killed.append(a), raising=False)
    monkeypatch.setattr(server.os, "getpgid", lambda pid: pid, raising=False)

    assert server.stop(pid_file) == 0 and killed == []  # no pid file: a server started by hand stays

    pid_file.write_text("424242", encoding="utf-8")
    monkeypatch.setattr(server, "_pid_alive", lambda pid: False)
    assert server.stop(pid_file) == 0 and killed == [] and not pid_file.exists()  # its process is gone

    pid_file.write_text("424242", encoding="utf-8")
    monkeypatch.setattr(server, "_pid_alive", lambda pid: True)
    assert server.stop(pid_file) == 0 and len(killed) == 1 and not pid_file.exists()


def test_start_reports_a_server_that_does_not_come_up(tmp_path, monkeypatch):
    class Exited:
        pid = 7

        def poll(self):
            return 1

    monkeypatch.setattr(server, "serving", lambda port, host=server.DEFAULT_BIND: False)
    monkeypatch.setattr(server, "server_environment", lambda base, env_file: {})
    monkeypatch.setattr(server, "prepare_home", lambda: tmp_path)
    monkeypatch.setattr(server, "LOG_FILE", tmp_path / "server.log")
    monkeypatch.setattr(server, "PID_FILE", tmp_path / "server.pid")
    monkeypatch.setattr(server.subprocess, "Popen", lambda *a, **k: Exited())
    assert server.start(4266, "127.0.0.1", wait=lambda s: None) == 1


def test_the_scripts_start_the_ops_server_with_the_stack():
    for script in ("scripts/run_job.ps1", "scripts/run_job.sh"):
        text = (server.PROJECT_ROOT / script).read_text(encoding="utf-8")
        assert "platform_ops.server start" in text and "platform_ops.server stop" in text, script


def test_the_powershell_pipeline_tags_survive_windows_powershell():
    """PowerShell 5.1 drops the quotes of a native argument: the JSON tags must be escaped there."""
    text = (server.PROJECT_ROOT / "scripts/run_job.ps1").read_text(encoding="utf-8")
    assert "$PSVersionTable.PSVersion.Major -lt 7" in text
    assert """$tags = $tags.Replace('"', '\\"')""" in text
