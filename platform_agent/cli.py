"""Human commands for agent workspaces (Module 9, ADR-020). Agents never run these.

    python -m platform_agent.cli create [--base main]
    python -m platform_agent.cli list
    python -m platform_agent.cli diff ws-1a2b3c4d
    python -m platform_agent.cli publish ws-1a2b3c4d --pr      # push agent/<id> and open a pull request
    python -m platform_agent.cli remove ws-1a2b3c4d [--keep-branch]

``publish`` is the only command that leaves this machine: it pushes the workspace branch and, with
``--pr``, opens a pull request whose title and body come from the proposal commit. Merging stays on GitHub.
"""

import argparse
import subprocess
import sys
from typing import List, Optional

from platform_agent import workspace as ws


def proposal(workspace: ws.Workspace) -> Optional[str]:
    """The proposal commit message, or None when the workspace has no committed change."""
    head = workspace.git("rev-parse", "HEAD").strip()
    if head == workspace.base_commit:
        return None
    return workspace.git("log", "-1", "--format=%B", head).strip()


def publish(workspace: ws.Workspace, open_pr: bool, base: str = "main") -> str:
    message = proposal(workspace)
    if message is None:
        raise ws.WorkspaceError(f"Workspace {workspace.id} has no proposal: the agent has not called propose")
    if workspace.git("status", "--porcelain").strip():
        raise ws.WorkspaceError(f"Workspace {workspace.id} has changes after its proposal: review them first")
    workspace.git("push", "-u", "origin", workspace.branch)
    if not open_pr:
        return f"Pushed {workspace.branch}"
    title, _, body = message.partition("\n")
    body = body.strip() + f"\n\nProposed by a NovaLake agent in workspace {workspace.id}. Review before merging."
    completed = subprocess.run(
        ["gh", "pr", "create", "--base", base, "--head", workspace.branch, "--title", title, "--body", body],
        cwd=str(workspace.path), capture_output=True, text=True, encoding="utf-8",
    )  # fmt: skip
    if completed.returncode != 0:
        raise ws.WorkspaceError(f"gh pr create failed: {completed.stderr.strip()[:500]}")
    return completed.stdout.strip()


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Manage NovaLake agent workspaces (human commands).")
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("create", help="Create a workspace from a commit or branch.")
    create.add_argument("--base", default="HEAD")
    create.add_argument("--id", default=None)
    commands.add_parser("list", help="List workspaces.")
    for name in ("diff", "publish", "remove"):
        command = commands.add_parser(name)
        command.add_argument("workspace")
        if name == "publish":
            command.add_argument("--pr", action="store_true", help="Also open a pull request (gh).")
            command.add_argument("--base", default="main")
        if name == "remove":
            command.add_argument("--keep-branch", action="store_true")
    args = parser.parse_args(argv)

    try:
        if args.command == "create":
            created = ws.create(args.id, args.base)
            print(f"{created.id} {created.path} (branch {created.branch})")
        elif args.command == "list":
            for item in ws.list_workspaces():
                changed = item.changed_files() if item.exists() else ["(missing worktree)"]
                print(f"{item.id}\t{item.branch}\t{len(changed)} changed\t{'proposed' if item.exists() and proposal(item) else ''}")
        elif args.command == "diff":
            print(ws.open_workspace(args.workspace).diff())
        elif args.command == "publish":
            print(publish(ws.open_workspace(args.workspace), args.pr, args.base))
        elif args.command == "remove":
            ws.remove(args.workspace, keep_branch=args.keep_branch)
            print(f"Removed {args.workspace}")
    except ws.WorkspaceError as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
