"""Nessie branch operations for write-audit-publish (ADR-013).

An orchestrated pipeline run writes every table to its own Nessie branch (``run-<run id>``),
evaluates the table checks there, and merges the branch into ``main`` only when every blocking
check passed. Readers of ``main`` never see a table from a run that failed its checks.

The client uses Nessie's REST API v2 with the standard library only, so it works in the
Dagster process, in Spark jobs, and from the command line without extra dependencies.

Command line (inside a NovaLake container)::

    python -m core.catalog list
    python -m core.catalog diff run-1a2b3c4d
    python -m core.catalog delete run-1a2b3c4d
"""

import argparse
import json
import sys
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional

from core.config import DEFAULT_BRANCH, NESSIE_API_URI

RUN_BRANCH_PREFIX = "run-"
# Hash of a Nessie branch that has no commits yet (the root of every repository).
NO_ANCESTOR_HASH = "2e1cfa82b035c26cbbbdae632cea070514eb8b773f616aaeaf668e2f0be8f10d"

Opener = Callable[[urllib.request.Request], Any]


class NessieError(RuntimeError):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(f"Nessie API returned HTTP {status}: {message}")
        self.status = status


@dataclass(frozen=True)
class Branch:
    name: str
    hash: str


def run_branch_name(run_id: str) -> str:
    """Branch for one orchestrated run. The 8-character prefix matches the run id shown in the Dagster UI."""
    return f"{RUN_BRANCH_PREFIX}{run_id[:8]}"


def _default_opener(request: urllib.request.Request) -> Any:
    return urllib.request.urlopen(request, timeout=30)


class NessieBranches:
    def __init__(self, api_uri: str = NESSIE_API_URI, opener: Optional[Opener] = None) -> None:
        self._api = api_uri.rstrip("/")
        self._open = opener or _default_opener

    def _request(self, method: str, path: str, body: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        data = json.dumps(body).encode("utf-8") if body is not None else None
        request = urllib.request.Request(
            f"{self._api}{path}", data=data, method=method, headers={"Content-Type": "application/json"}
        )
        try:
            with self._open(request) as response:
                payload = response.read()
        except urllib.error.HTTPError as error:
            raise NessieError(error.code, error.read().decode("utf-8", "replace")[:500]) from error
        return json.loads(payload) if payload else {}

    @staticmethod
    def _ref(name: str) -> str:
        return urllib.parse.quote(name, safe="")

    def get(self, name: str) -> Branch:
        reference = self._request("GET", f"/trees/{self._ref(name)}")["reference"]
        return Branch(reference["name"], reference["hash"])

    def history(self, name: str, limit: int = 20) -> List[Dict[str, Any]]:
        """A branch's newest commits, newest first: hash, time, and message (Module 12: a past publish of main is
        ``main@<hash>``)."""
        entries = self._request("GET", f"/trees/{self._ref(name)}/history?max-records={int(limit)}")["logEntries"]
        return [{"hash": e["commitMeta"]["hash"], "time": e["commitMeta"].get("commitTime"),
                 "message": e["commitMeta"].get("message", "")} for e in entries]

    def list(self) -> List[Branch]:
        references = self._request("GET", "/trees")["references"]
        return [Branch(ref["name"], ref["hash"]) for ref in references if ref["type"] == "BRANCH"]

    def create(self, name: str, source: str = DEFAULT_BRANCH) -> Branch:
        origin = self.get(source)
        query = urllib.parse.urlencode({"name": name, "type": "BRANCH"})
        reference = self._request(
            "POST", f"/trees?{query}", {"type": "BRANCH", "name": origin.name, "hash": origin.hash}
        )["reference"]
        return Branch(reference["name"], reference["hash"])

    def ensure(self, name: str, source: str = DEFAULT_BRANCH) -> Branch:
        """Create ``name`` from ``source`` unless it exists. Parallel run steps may race to create it."""
        try:
            return self.create(name, source)
        except NessieError as error:
            if error.status != 409:
                raise
            return self.get(name)

    def changed_tables(self, name: str, target: str = DEFAULT_BRANCH) -> List[str]:
        """Tables whose content differs between ``target`` and ``name`` (``gold.daily_revenue``)."""
        diff = self._request("GET", f"/trees/{self._ref(target)}/diff/{self._ref(name)}")
        # The diff also lists namespaces (new ones on a fresh catalog); keep tables only.
        return sorted(
            ".".join(entry["key"]["elements"])
            for entry in diff.get("diffs", [])
            if (entry.get("to") or entry.get("from") or {}).get("type") == "ICEBERG_TABLE"
        )

    def merge(self, name: str, target: str = DEFAULT_BRANCH, message: str = "") -> str:
        """Merge ``name`` into ``target``. Returns the new hash of ``target``.

        The target hash is the one read just before merging, so a concurrent change to ``target``
        makes Nessie reject the merge instead of publishing on top of state the run never saw.
        """
        source = self.get(name)
        destination = self.get(target)
        if destination.hash == NO_ANCESTOR_HASH:
            # A new catalog: ``target`` has no commits, and Nessie cannot merge into a reference without
            # history ("No common ancestor"). Fast-forward it to the branch instead, pinned the same way.
            reference = self._request(
                "PUT",
                f"/trees/{self._ref(destination.name)}@{destination.hash}",
                {"type": "BRANCH", "name": source.name, "hash": source.hash},
            )["reference"]
            return reference["hash"]
        result = self._request(
            "POST",
            f"/trees/{self._ref(destination.name)}@{destination.hash}/history/merge",
            {
                "fromRefName": source.name,
                "fromHash": source.hash,
                "message": message or f"Publish {source.name} into {destination.name}",
            },
        )
        return result.get("resultantTargetHash") or self.get(target).hash

    def delete(self, name: str) -> None:
        if name == DEFAULT_BRANCH:
            raise ValueError("Refusing to delete the default branch.")
        from core.environments import load_environments

        environment = load_environments().of_branch(name)
        if environment is not None and not environment.is_feature:
            raise ValueError(f"Refusing to delete {name}: it holds the data of the environment {environment.name}.")
        branch = self.get(name)
        self._request("DELETE", f"/trees/{self._ref(branch.name)}@{branch.hash}")


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Inspect and clean up NovaLake Nessie branches.")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list", help="List branches (failed or unpublished runs keep theirs).")
    diff = commands.add_parser("diff", help="Tables a branch changed compared with main.")
    diff.add_argument("branch")
    delete = commands.add_parser("delete", help="Delete a branch (never main).")
    delete.add_argument("branch")
    args = parser.parse_args(argv)

    nessie = NessieBranches()
    if args.command == "list":
        for branch in nessie.list():
            print(f"{branch.name}\t{branch.hash}")
    elif args.command == "diff":
        for table in nessie.changed_tables(args.branch):
            print(table)
    elif args.command == "delete":
        nessie.delete(args.branch)
        print(f"Deleted {args.branch}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
