"""M34 CLI adapter for ``contracts/learning_notes.md``.

Public entry point: ``note_main(argv)``; it dispatches append, input,
interpretation, and list operations and emits JSON.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date
from pathlib import Path
from typing import Sequence

from ky.models import ContractError
from ky.workspace import find_workspace, load_workspace

from . import append_note, build_notes_input, load_notes, submit_interpretation


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ky learn-note")
    commands = parser.add_subparsers(dest="command", required=True)
    append = commands.add_parser("append")
    append.add_argument("--date", required=True)
    text = append.add_mutually_exclusive_group(required=True)
    text.add_argument("--text")
    text.add_argument("--text-file")
    _workspace_arg(append)
    package = commands.add_parser("input")
    package.add_argument("--as-of", required=True)
    package.add_argument("--knowledge-point")
    _workspace_arg(package)
    interpret = commands.add_parser("interpret")
    interpret.add_argument("--proposal", required=True)
    _workspace_arg(interpret)
    listing = commands.add_parser("list")
    listing.add_argument("--through")
    _workspace_arg(listing)
    return parser


def _workspace_arg(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--workspace")


def _read_text(args: argparse.Namespace) -> str:
    if args.text is not None:
        return args.text
    return Path(args.text_file).read_bytes().decode("utf-8")


def _execute(args: argparse.Namespace):
    root = find_workspace(explicit=args.workspace)
    workspace = load_workspace(root)
    if args.command == "append":
        return append_note(workspace, _read_text(args), recorded_on=date.fromisoformat(args.date))
    if args.command == "input":
        return build_notes_input(
            workspace,
            as_of=date.fromisoformat(args.as_of),
            knowledge_point_id=args.knowledge_point,
        )
    if args.command == "interpret":
        return submit_interpretation(workspace, args.proposal)
    through = date.fromisoformat(args.through) if args.through else None
    return load_notes(workspace, through=through)


def note_main(argv: Sequence[str] | None = None) -> int:
    """Run one learning-notes operation, mapping contract failures to exit 2."""
    try:
        args = _parser().parse_args(argv)
        result = _execute(args)
    except SystemExit as exc:
        return 0 if exc.code == 0 else 3
    except (ContractError, OSError, ValueError) as exc:
        print(f"learning note violation: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0
