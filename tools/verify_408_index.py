"""M5 real-question index verifier CLI; rules live in ``ky.exam.index_verify``.

Usage:  py -3.12 tools/verify_408_index.py [path ...]
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from ky.exam.index_verify import verify  # noqa: E402
from ky.models import ContractError  # noqa: E402
from ky.workspace import load_workspace  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("paths", nargs="*", type=Path)
    ap.add_argument("--workspace", type=Path)
    args = ap.parse_args()
    try:
        workspace = load_workspace(args.workspace)
        from ky.ledger import load_ledger

        ledger_path = workspace.require("reference.ledger")
        materials = {item.resource_id: item for item in load_ledger(ledger_path)}
        targets = args.paths or sorted(
            path
            for subject in workspace.exam_indexes
            for path in workspace.require_all(f"reference.exam_indexes.{subject}")
        )
    except ContractError as exc:
        print(f"contract violation: {exc}", file=sys.stderr)
        return 2
    if not targets:
        print("no exam index files are registered", file=sys.stderr)
        return 2

    failed = False
    for path in targets:
        try:
            problems = verify(path, workspace, materials)
        except ContractError as exc:
            print(f"contract violation: {exc}", file=sys.stderr)
            return 2
        print(f"{path.name}: {'OK' if not problems else f'FAIL ({len(problems)})'}")
        for problem in problems[:12]:
            print(f"   - {problem}")
        failed = failed or bool(problems)
    print("\nALL INDEX FILES VERIFIED" if not failed else "\nVERIFICATION FAILED")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
