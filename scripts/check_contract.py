"""Fail when metadata/datasets.yaml changes a table schema without the matching version bump (ADR-014).

CI runs it on pull requests against the base branch:

    python scripts/check_contract.py --base origin/main

Breaking changes (removed column, changed type or nullability, changed key or grain, a tightened
constraint or a new foreign key) need a major version bump of the dataset; added columns and relaxed
constraints need at least a minor bump. A changed or removed case in metadata/definitions (the pinned
meaning of a Gold product) needs a major bump of that product (ADR-021). See core/contracts.py.
"""

import argparse
import subprocess
import sys
from pathlib import Path

import yaml

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from core.contracts import (  # noqa: E402
    CONTRACT_PATH,
    DEFINITIONS_DIR,
    definition_violations,
    load_contract,
    load_definitions,
    parse_contract,
    parse_definition_texts,
    version_violations,
)

CONTRACT_RELATIVE_PATH = CONTRACT_PATH.relative_to(PROJECT_ROOT).as_posix()
DEFINITIONS_RELATIVE_PATH = DEFINITIONS_DIR.relative_to(PROJECT_ROOT).as_posix()


def git(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=PROJECT_ROOT, capture_output=True, text=True, encoding="utf-8")


def base_contract_text(base: str) -> str:
    result = git("show", f"{base}:{CONTRACT_RELATIVE_PATH}")
    if result.returncode != 0:
        raise SystemExit(f"Cannot read {CONTRACT_RELATIVE_PATH} at {base}: {result.stderr.strip()}")
    return result.stdout


def base_definition_texts(base: str) -> list:
    """The product definition files at ``base``; none when the base predates them."""
    listing = git("ls-tree", "--name-only", f"{base}:{DEFINITIONS_RELATIVE_PATH}")
    if listing.returncode != 0:
        return []
    names = [name for name in listing.stdout.split() if name.endswith(".yaml")]
    return [git("show", f"{base}:{DEFINITIONS_RELATIVE_PATH}/{name}").stdout for name in names]


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--base", default="origin/main", help="Git ref with the published contract.")
    args = parser.parse_args(argv)

    document = yaml.safe_load(base_contract_text(args.base))
    if int(document.get("format_version", 1)) < 2:
        print(f"{args.base} has an unversioned contract (format 1); nothing to compare yet.")
        return 0

    base_contract, contract = parse_contract(document), load_contract()
    violations = version_violations(base_contract, contract) + definition_violations(
        base_contract, contract, parse_definition_texts(base_definition_texts(args.base)), load_definitions()
    )
    if violations:
        print(f"Contract changes against {args.base} need a version bump:")
        for violation in violations:
            print(f"  - {violation}")
        return 1
    print(f"Contract changes against {args.base} are versioned correctly.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
