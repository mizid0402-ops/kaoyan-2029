"""M67 command interface (contracts/exam_year_intake.md); public entry point: ``intake_main``."""

import argparse
import json
import sys

from ky.models import ContractError
from ky.workspace import load_workspace

from . import (
    IntakeProblems, approve_exam_year, land_exam_year, open_exam_year, preview_exam_year,
    register_exam_year, show_exam_year, verify_exam_year,
)
from .candidate import NATIONAL
from .preview import render_preview


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ky intake", description="年度真题接入")
    actions = parser.add_subparsers(dest="action", required=True)
    opening = actions.add_parser("open")
    opening.add_argument("kind", choices=["exam-year"])
    opening.add_argument("--subject", required=True)
    opening.add_argument("--year", type=int, required=True)
    opening.add_argument("--paper-source", default=NATIONAL)
    opening.add_argument("--paper", required=True)
    opening.add_argument("--answers", required=True)
    opening.add_argument("--confirm-sources", action="store_true")
    opening.add_argument("--workspace")
    for action in ("preview", "approve", "show", "land", "register", "verify"):
        command = actions.add_parser(action)
        command.add_argument("intake_id")
        command.add_argument("--workspace")
        if action == "approve":
            command.add_argument("--preview", type=int, required=True)
    return parser


def _open(ws, args) -> int:
    result = open_exam_year(
        ws, subject=args.subject, year=args.year, paper_source=args.paper_source,
        paper=args.paper, answers=args.answers, confirm=args.confirm_sources,
    )
    print(f"{result['intake_id']}：{result['identity']}")
    for role, source in result["sources"].items():
        print(f"{role}：{source}")
    if result["draft"] is None:
        print("未写入；核对两份资料后，加 --confirm-sources 开单。")
    else:
        print(f"已开单：{result['draft']}")
    return 0


def _report_verification(result: dict) -> int:
    statuses = set()
    for label, check in result["checks"].items():
        status = check["status"]
        statuses.add(status)
        print(f"{label}: {status}")
        for problem in check["problems"]:
            print(f"  {problem}")
    return 2 if "error" in statuses else int("failed" in statuses)


def _run(ws, args) -> int:
    action = args.action
    if action == "open":
        return _open(ws, args)
    intake_id = args.intake_id
    if action == "preview":
        print(render_preview(preview_exam_year(ws, intake_id)), end="")
    elif action == "approve":
        approve_exam_year(ws, intake_id, args.preview)
        print(f"已批准：{intake_id} / 预览 {args.preview}")
    elif action == "show":
        print(json.dumps(show_exam_year(ws, intake_id), ensure_ascii=False, indent=2))
    elif action == "register":
        print(register_exam_year(ws, intake_id))
    return 0


def intake_main(argv: list[str]) -> int:
    try:
        args = _parser().parse_args(argv)
    except SystemExit as exc:
        return int(exc.code)
    try:
        if args.action == "verify":
            return _report_verification(verify_exam_year(args.workspace, args.intake_id))
        if args.action == "land":
            result = land_exam_year(args.workspace, args.intake_id)
            if result["already_completed"]:
                print(f"已完成：{args.intake_id}")
                return 0
            return _report_verification(result)
        return _run(load_workspace(args.workspace), args)
    except IntakeProblems as exc:
        print(exc, file=sys.stderr)
        return 1
    except (ContractError, OSError, UnicodeError, json.JSONDecodeError) as exc:
        print(exc, file=sys.stderr)
        return 2
