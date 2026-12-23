"""M36 CLI; see contracts/daily_learning_content.md.

Public entry: daily_content_main. Preparation, submission and reading use the
same public ports as AI clients and the local web companion.
"""

import argparse
import json
import sys
from datetime import date

from ky.models import ContractError
from ky.workspace import load_workspace

from . import (
    build_daily_input, build_daily_preview_input, load_daily_content,
    load_daily_preview, save_daily_preview, submit_daily_content,
)


def daily_content_main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="ky daily-content")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("input", "show", "submit", "preview-input", "preview-submit",
                 "preview-show"):
        command = commands.add_parser(name)
        command.add_argument("--workspace")
        if name in {"submit", "preview-submit"}:
            command.add_argument("--proposal", required=True)
        else:
            command.add_argument("--date", required=True)
    try:
        args = parser.parse_args(argv)
        workspace = load_workspace(args.workspace)
        if args.command == "submit":
            result = submit_daily_content(workspace, args.proposal)
        elif args.command == "preview-submit":
            result = save_daily_preview(workspace, args.proposal)
        else:
            day = date.fromisoformat(args.date)
            ports = {
                "input": build_daily_input,
                "show": load_daily_content,
                "preview-input": build_daily_preview_input,
                "preview-show": load_daily_preview,
            }
            port = ports[args.command]
            result = port(workspace, day)
    except SystemExit as exc:
        return 0 if exc.code == 0 else 3
    except (ContractError, OSError, ValueError) as exc:
        print(f"daily content violation: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0
