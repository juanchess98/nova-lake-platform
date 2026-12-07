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
