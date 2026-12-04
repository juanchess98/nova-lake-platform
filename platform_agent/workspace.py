"""Agent workspaces: one git worktree per agent task, outside the project (Module 9, ADR-020).

A workspace is a worktree of this repository on branch ``agent/<id>``, created from a base commit and
placed in the agent workspaces directory (``core.config.agent_workspaces_dir``). The agent edits files
only there. The base commit is kept as the ref ``refs/novalake/base/<id>``, so the workspace's changes
are always ``git diff <base>``, committed or not.

Everything here runs ``git`` on the host. Nothing pushes, merges, or touches ``main``: publishing a
workspace (push and pull request) is a human command (``python -m platform_agent.cli publish``).
"""

import hashlib
import os
import secrets
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional, Sequence

from core.config import PROJECT_ROOT, WORKSPACE_ID_PATTERN, agent_workspaces_dir, workspace_root

BRANCH_PREFIX = "agent/"
BASE_REF_PREFIX = "refs/novalake/base/"
AGENT_IDENTITY = ("NovaLake agent", "agent@novalake.local")
REPO_ROOT = PROJECT_ROOT  # the repository workspaces are cut from (tests point it at a temporary one)


class WorkspaceError(RuntimeError):
    """A workspace git operation failed or the workspace does not exist."""


def git(args: Sequence[str], cwd: Optional[Path] = None, check: bool = True) -> str:
    completed = subprocess.run(
        ["git", *args], cwd=str(cwd or REPO_ROOT), capture_output=True, text=True, encoding="utf-8", errors="replace"
    )
    if check and completed.returncode != 0:
        raise WorkspaceError(f"git {' '.join(args[:3])} failed: {completed.stderr.strip()[:500]}")
    return completed.stdout


def new_id() -> str:
    return f"ws-{secrets.token_hex(4)}"


@dataclass(frozen=True)
class Workspace:
    id: str

    @property
    def path(self) -> Path:
        return workspace_root(self.id)

    @property
    def branch(self) -> str:
        return f"{BRANCH_PREFIX}{self.id}"

    @property
    def base_ref(self) -> str:
        return f"{BASE_REF_PREFIX}{self.id}"

    def git(self, *args: str, check: bool = True) -> str:
        return git(args, cwd=self.path, check=check)

    @property
    def base_commit(self) -> str:
        return git(["rev-parse", self.base_ref]).strip()

    def exists(self) -> bool:
        return (self.path / ".git").exists() and bool(git(["rev-parse", "--verify", "--quiet", self.base_ref], check=False).strip())

    def changed_files(self) -> List[str]:
        """Files that differ from the base commit, committed or not, including new files."""
        tracked = self.git("diff", "--name-only", self.base_commit).split()
        untracked = self.git("ls-files", "--others", "--exclude-standard").split()
        return sorted(set(tracked) | set(untracked))

    def diff(self) -> str:
        """The workspace's patch against its base commit (new files included)."""
        self.git("add", "--all", "--intent-to-add")
        return self.git("diff", self.base_commit)

    def fingerprint(self) -> str:
        """Identifies the current content of the workspace, to tie a validation run to it."""
        return hashlib.sha256(self.diff().encode("utf-8")).hexdigest()[:16]

    def commit(self, message: str) -> str:
        """Commit every change on the workspace branch; returns the commit id."""
        name, email = AGENT_IDENTITY
        self.git("add", "--all")
        if not self.git("status", "--porcelain").strip():
            raise WorkspaceError("Nothing new to commit: the current changes are already proposed")
        self.git("-c", f"user.name={name}", "-c", f"user.email={email}", "commit", "--no-verify", "-q", "-m", message)
        return self.git("rev-parse", "HEAD").strip()

    def rebase_point(self) -> None:
        """Make the current HEAD the base (used by evaluations after preparing the workspace)."""
        git(["update-ref", self.base_ref, self.git("rev-parse", "HEAD").strip()])


def snapshot_worktree() -> str:
    """A commit of the checkout's current files (tracked and untracked, minus ignored ones) on top of HEAD.

    It uses a temporary index and moves no ref: the branch, the index, and the files stay as they are. Used
    to start workspaces from uncommitted work, such as new evaluation scenarios.
    """
    with tempfile.TemporaryDirectory(prefix="novalake-index-") as directory:
        env = {**os.environ, "GIT_INDEX_FILE": str(Path(directory) / "index")}

        def run(*args: str) -> str:
            completed = subprocess.run(["git", *args], cwd=str(REPO_ROOT), env=env, capture_output=True, text=True, encoding="utf-8")
            if completed.returncode != 0:
                raise WorkspaceError(f"git {args[0]} failed: {completed.stderr.strip()[:500]}")
            return completed.stdout.strip()

        run("add", "--all")
        tree = run("write-tree")
        name, email = AGENT_IDENTITY
        return run("-c", f"user.name={name}", "-c", f"user.email={email}", "commit-tree", tree, "-p", "HEAD", "-m", "Working tree snapshot")


def create(workspace_id: Optional[str] = None, base: str = "HEAD") -> Workspace:
    """Create a workspace from ``base`` (a commit or branch of this repository)."""
    workspace = Workspace(workspace_id or new_id())
    if not WORKSPACE_ID_PATTERN.match(workspace.id):
        raise WorkspaceError(f"Invalid workspace id {workspace.id!r}")
    if workspace.path.exists():
        raise WorkspaceError(f"{workspace.path} already exists")
    agent_workspaces_dir().mkdir(parents=True, exist_ok=True)
    commit = git(["rev-parse", "--verify", f"{base}^{{commit}}"]).strip()
    git(["worktree", "add", "-q", "-b", workspace.branch, str(workspace.path), commit])
    git(["update-ref", workspace.base_ref, commit])
    return workspace


def open_workspace(workspace_id: str) -> Workspace:
    workspace = Workspace(workspace_id)
    if not workspace.exists():
        raise WorkspaceError(f"Workspace {workspace_id} does not exist")
    return workspace


def list_workspaces() -> List[Workspace]:
    refs = git(["for-each-ref", "--format=%(refname)", BASE_REF_PREFIX]).split()
    return [Workspace(ref[len(BASE_REF_PREFIX):]) for ref in refs]


def remove(workspace_id: str, keep_branch: bool = False) -> None:
    """Delete the worktree, its base ref, and (unless kept) its branch."""
    workspace = Workspace(workspace_id)
    if workspace.path.exists():
        git(["worktree", "remove", "--force", str(workspace.path)], check=False)
        for attempt in range(5):  # Docker's file sharing can hold the directory for a moment (Windows)
            shutil.rmtree(workspace.path, ignore_errors=True)
            if not workspace.path.exists():
                break
            time.sleep(1 + attempt)
    git(["worktree", "prune"], check=False)
    git(["update-ref", "-d", workspace.base_ref], check=False)
    if not keep_branch:
        git(["branch", "-D", workspace.branch], check=False)
