"""M14 CLI for declaring a workspace subject (``contracts/workspace.md`` §6.6).

Public interface: :func:`subject_main`.
"""

from __future__ import annotations

import argparse
import json
import sys

from ky.models import ContractError
from ky.workspace import load_workspace
from ky.workspace_registration import apply_registration, prepare_registration


def subject_main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ky subject")
    parser.add_argument("command", choices=["add"])
    parser.add_argument("--id", required=True)
    parser.add_argument("--name", required=True)
    parser.add_argument("--question-source", required=True,
                        choices=["full_exam", "partial_recall", "textbook_only"])
    parser.add_argument("--tree-grammar", default="flat")
    parser.add_argument("--workspace")
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return 0 if exc.code == 0 else 3
    try:
        workspace = load_workspace(args.workspace)
        change = prepare_registration(
            workspace,
            add_subjects={args.id: {
                "name": args.name,
                "tree_grammar": args.tree_grammar,
                "question_source": args.question_source,
            }},
        )
        result = apply_registration(change)
    except (ContractError, OSError, ValueError) as exc:
        print(f"workspace registration violation: {exc}", file=sys.stderr)
        return 2
    print(json.dumps({"subject_id": args.id, "result": result,
                      "changed_keys": list(change.changed_keys)}, ensure_ascii=False))
    return 0
