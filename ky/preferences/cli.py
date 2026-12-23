"""M63 CLI (``contracts/preferences.md``); public entry point: ``preferences_main``."""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict
from typing import Sequence

from ky.models import ContractError
from ky.workspace import find_workspace, load_workspace

from .check import check_config


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ky preferences")
    commands = parser.add_subparsers(dest="command", required=True)
    check = commands.add_parser("check", help="Check personal preferences and registrations.")
    check.add_argument("--workspace")
    check.add_argument("--json", action="store_true")
    return parser


def preferences_main(argv: Sequence[str] | None = None) -> int:
    """Report configuration findings separately from workspace load errors."""
    args = _parser().parse_args(argv)
    try:
        workspace = load_workspace(find_workspace(explicit=args.workspace))
    except ContractError as exc:
        print(f"工作区注册表错误：{exc}", file=sys.stderr)
        return 2

    findings = check_config(workspace)
    if args.json:
        print(json.dumps({"findings": [asdict(finding) for finding in findings]},
                         ensure_ascii=False))
    elif findings:
        for finding in findings:
            print(f"{finding.field}: {finding.problem}")
    else:
        print("配置体检通过")
    return 1 if findings else 0
