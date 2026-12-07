"""Environment worktrees on the host (ADR-024): the code each environment runs.

Each environment's code is a git worktree of its branch in ``core.environments.environments_dir()``
(``../novalake-environments`` next to the project), checked out at a detached commit so the same branch can stay
checked out in the project. Containers mount the directory read-only, and pipeline runs execute the worktree of
their environment. The branch read is the remote one (``origin/dev``) when it exists, because promotion merges
pull requests on the remote; otherwise the local branch.

    python -m platform_ops.environments init          # local dev and uat branches from main if missing, then sync
    python -m platform_ops.environments sync dev      # fetch, then move dev's worktree to the branch's commit
    python -m platform_ops.environments sync --all
    python -m platform_ops.environments list

These commands never push, merge, or change a branch other than creating a missing one from production.
"""

import argparse
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, List, Optional, Sequence

from core.config import PROJECT_ROOT
from core.environments import Environment, Environments, environments_dir, load_environments

Git = Callable[..., str]


class OperationError(RuntimeError):
    """A git step could not be done; the message says what to do."""


def run_git(*args: str, cwd: Path) -> str:
    result = subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True)
    if result.returncode != 0:
        raise OperationError(f"git {' '.join(args)} failed: {(result.stderr or result.stdout).strip()}")
    return result.stdout.strip()


@dataclass(frozen=True)
class WorktreeState:
    environment: str
    git_branch: str
    source: Optional[str]  # the ref the worktree follows (origin/dev or dev), None if the branch does not exist
    source_commit: Optional[str]
    path: Path
    commit: Optional[str]  # the worktree's commit, None if it does not exist

    @property
    def current(self) -> bool:
        return self.commit is not None and self.commit == self.source_commit


class EnvironmentWorktrees:
    def __init__(
        self,
        repo: Path = PROJECT_ROOT,
        root: Optional[Path] = None,
        environments: Optional[Environments] = None,
        git: Git = run_git,
    ) -> None:
        self.repo = repo
        self.root = root or environments_dir()
        self.environments = environments or load_environments()
        self._git = git

    def git(self, *args: str, cwd: Optional[Path] = None) -> str:
        return self._git(*args, cwd=cwd or self.repo)

    def _verify(self, ref: str) -> Optional[str]:
        try:
            return self.git("rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}") or None
        except OperationError:
            return None

    def source(self, environment: Environment) -> Optional[str]:
        """The ref an environment's worktree follows: the remote branch if it exists, else the local one."""
        for ref in (f"{self.environments.remote}/{environment.git_branch}", environment.git_branch):
            if self._verify(ref):
                return ref
        return None

    def path(self, environment: Environment) -> Path:
        return self.root / environment.directory

    def state(self, environment: Environment) -> WorktreeState:
        source = self.source(environment)
        path = self.path(environment)
        commit = None
        if (path / ".git").exists():
            commit = self.git("rev-parse", "HEAD", cwd=path)
        return WorktreeState(
            environment.name, environment.git_branch, source, self._verify(source) if source else None, path, commit
        )

    def fetch(self) -> None:
        try:
            self.git("fetch", "--quiet", self.environments.remote)
        except OperationError:
            pass  # offline, or no remote: local branches still work

    def create_missing_branches(self) -> List[str]:
        """Create the local branch of every environment that has none, from production's branch."""
        production = self.environments.production()
        base = self.source(production)
        if base is None:
            raise OperationError(f"Production's branch {production.git_branch} does not exist")
        created = []
        for environment in self.environments.environments:
            if self.source(environment) is None:
                self.git("branch", environment.git_branch, base)
                created.append(environment.git_branch)
        return created

    def sync(self, environment: Environment) -> WorktreeState:
        """Move an environment's worktree to its branch's commit (creating the worktree if needed)."""
        source = self.source(environment)
        if source is None:
            raise OperationError(
                f"Branch {environment.git_branch} does not exist. Run: python -m platform_ops.environments init"
            )
        path = self.path(environment)
        if (path / ".git").exists():
            if self.git("status", "--porcelain", cwd=path):
                raise OperationError(f"The worktree of {environment.name} at {path} has local changes; it is not a place to edit")
            self.git("checkout", "--quiet", "--detach", source, cwd=path)
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            self.git("worktree", "add", "--quiet", "--detach", str(path), source)
        return self.state(environment)

    # --- Features (console actions, ADR-024) ---------------------------------------------------------------

    def commit(self, path: Path) -> str:
        return self.git("rev-parse", "HEAD", cwd=path)

    def has_changes(self, path: Path) -> bool:
        return bool(self.git("status", "--porcelain", cwd=path))

    def local_branch_exists(self, branch: str) -> bool:
        return self._verify(f"refs/heads/{branch}") is not None

    def remote_branch_exists(self, branch: str) -> bool:
        return self._verify(f"refs/remotes/{self.environments.remote}/{branch}") is not None

    def create_feature(self, feature: Environment) -> WorktreeState:
        """A worktree on the feature's own git branch (not detached: people commit there), created from the
        branch of the environment features start from. An existing local branch is reused, never reset."""
        path = self.path(feature)
        if path.exists():
            raise OperationError(f"{path} already exists: the feature {feature.name} has a worktree")
        if self.local_branch_exists(feature.git_branch):
            args = ["worktree", "add", "--quiet", str(path), feature.git_branch]
        else:
            base = self.environments.get(self.environments.features_created_from)
            source = self.source(base)
            if source is None:
                raise OperationError(f"Branch {base.git_branch} does not exist. Run: python -m platform_ops.environments init")
            args = ["worktree", "add", "--quiet", "--no-track", "-b", feature.git_branch, str(path), source]
        path.parent.mkdir(parents=True, exist_ok=True)
        self.git(*args)
        return self.state(feature)

    def is_merged(self, feature: Environment) -> bool:
        """Whether the feature's commits are all in the remote branch of the environment it promotes to."""
        base = self.environments.get(self.environments.features_created_from)
        target = self.source(base)
        if target is None or not self.local_branch_exists(feature.git_branch):
            return False
        try:
            self.git("merge-base", "--is-ancestor", f"refs/heads/{feature.git_branch}", target)
            return True
        except OperationError:
            return False

    def remove_feature(self, feature: Environment, attempts: int = 5, delay_seconds: float = 3.0) -> None:
        """Remove the feature's worktree; refused when it has uncommitted changes. On Windows a file another
        process just read (a container's bind mount, a sync client) can stay locked for a moment, so the removal
        is retried before it fails."""
        path = self.path(feature)
        if (path / ".git").exists() and self.has_changes(path):
            raise OperationError(f"The worktree of {feature.name} at {path} has uncommitted changes: commit or discard them first")
        for attempt in range(1, attempts + 1):
            try:
                if (path / ".git").exists():
                    # Checked clean above; --force also removes ignored files such as caches.
                    self.git("worktree", "remove", "--force", str(path))
                elif path.exists():
                    shutil.rmtree(path)  # a removal that stopped halfway: git no longer lists it
                break
            except (OperationError, OSError) as error:
                if attempt == attempts:
                    raise OperationError(f"Could not remove {path}: {error}. Close what uses it, then retry.") from error
                time.sleep(delay_seconds)
        self.git("worktree", "prune")


def _print_state(state: WorktreeState) -> None:
    commit = state.commit[:8] if state.commit else "no worktree"
    source = f"{state.source} {state.source_commit[:8]}" if state.source and state.source_commit else "no branch"
    mark = "current" if state.current else "behind" if state.commit else "missing"
    print(f"{state.environment:10} {source:28} worktree {commit:12} {mark:8} {state.path}")


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Keep the worktree of each NovaLake environment (ADR-024).")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("init", help="Create missing environment branches from production (local only), then sync all.")
    sync = commands.add_parser("sync", help="Fetch, then move environment worktrees to their branch's commit.")
    sync.add_argument("environment", nargs="?")
    sync.add_argument("--all", action="store_true")
    commands.add_parser("list", help="Each environment's branch, worktree, and whether it is current.")
    args = parser.parse_args(argv)

    worktrees = EnvironmentWorktrees()
    environments = worktrees.environments
    try:
        if args.command == "init":
            worktrees.fetch()
            for branch in worktrees.create_missing_branches():
                print(f"Created local branch {branch} from {environments.production().git_branch}; "
                      f"push it to share it: git push {environments.remote} {branch}")
            for environment in environments.environments:
                _print_state(worktrees.sync(environment))
        elif args.command == "sync":
            if not args.all and not args.environment:
                parser.error("name an environment or pass --all")
            worktrees.fetch()
            chosen = environments.environments if args.all else (environments.get(args.environment),)
            for environment in chosen:
                _print_state(worktrees.sync(environment))
        else:
            for environment in environments.environments:
                _print_state(worktrees.state(environment))
    except (OperationError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
