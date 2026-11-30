"""Fail when metadata/datasets.yaml changes a table schema without the matching version bump (ADR-014).

CI runs it on pull requests against the base branch:

    python scripts/check_contract.py --base origin/main

Breaking changes (removed column, changed type or nullability, changed key or grain) need a major
version bump of the dataset; added columns need at least a minor bump. See core/contracts.py.
"""

import argparse
import subprocess
import sys
from pathlib import Path

import yaml

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from core.contracts import CONTRACT_PATH, load_contract, parse_contract, version_violations  # noqa: E402

CONTRACT_RELATIVE_PATH = CONTRACT_PATH.relative_to(PROJECT_ROOT).as_posix()


def base_contract_text(base: str) -> str:
    result = subprocess.run(
        ["git", "show", f"{base}:{CONTRACT_RELATIVE_PATH}"],
        cwd=PROJECT_ROOT,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise SystemExit(f"Cannot read {CONTRACT_RELATIVE_PATH} at {base}: {result.stderr.strip()}")
    return result.stdout


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--base", default="origin/main", help="Git ref with the published contract.")
    args = parser.parse_args(argv)

    document = yaml.safe_load(base_contract_text(args.base))
    if int(document.get("format_version", 1)) < 2:
        print(f"{args.base} has an unversioned contract (format 1); nothing to compare yet.")
        return 0

    violations = version_violations(parse_contract(document), load_contract())
    if violations:
        print(f"Contract changes against {args.base} need a version bump:")
        for violation in violations:
            print(f"  - {violation}")
        return 1
    print(f"Contract changes against {args.base} are versioned correctly.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
