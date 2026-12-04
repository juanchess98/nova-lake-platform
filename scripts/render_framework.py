"""Regenerate the tables of docs/framework.md from governance/framework.yaml (ADR-021).

    python scripts/render_framework.py          # rewrite the generated sections
    python scripts/render_framework.py --check  # exit 1 if they are out of date (tests/test_governance.py does too)
"""

import argparse
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from core.governance import FRAMEWORK_DOC, render_framework_doc  # noqa: E402


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="Only check that the generated sections are current.")
    args = parser.parse_args(argv)

    current = FRAMEWORK_DOC.read_text(encoding="utf-8")
    rendered = render_framework_doc(current)
    if args.check:
        if rendered != current:
            print("docs/framework.md is out of date: run python scripts/render_framework.py")
            return 1
        print("docs/framework.md is current.")
        return 0
    FRAMEWORK_DOC.write_text(rendered, encoding="utf-8", newline="\n")
    print("docs/framework.md regenerated." if rendered != current else "docs/framework.md was already current.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
