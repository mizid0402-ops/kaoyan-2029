"""M73 CLI (contracts/textbook_tree_intake.md); public entry point: textbook_intake_main."""

import argparse
import json
import re
import sys

from ky.models import ContractError
from ky.workspace import load_workspace

from . import (
    TextbookIntakeProblems, approve_textbook_tree, land_textbook_tree, open_textbook_tree,
    preview_textbook_tree, show_textbook_tree, verify_textbook_tree,
)
from .preview import MODE_LABELS, render_preview


def _chapters(text: str) -> tuple[int, int]:
    match = re.fullmatch(r"([0-9]+)(?:-([0-9]+))?", text)
    if match is None:
        raise argparse.ArgumentTypeError("章范围须为 A-B 或单个 N")
    first = int(match[1])
    last = int(match[2]) if match[2] else first
    if not 1 <= first <= last:
        raise argparse.ArgumentTypeError("章范围须满足 1 ≤ A ≤ B")
    return first, last


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ky textbook-intake", description="教材建树接入")
    actions = parser.add_subparsers(dest="action", required=True)
    opening = actions.add_parser("open")
    opening.add_argument("--subject", required=True)
    opening.add_argument("--resource", required=True)
    opening.add_argument("--book", required=True)
    opening.add_argument("--chapters", type=_chapters)
    opening.add_argument("--view")
    opening.add_argument("--confirm-sources", action="store_true")
    opening.add_argument("--workspace")
    for action in ("preview", "approve", "show", "land", "verify"):
        command = actions.add_parser(action)
        command.add_argument("intake_id")
        command.add_argument("--workspace")
        if action == "approve":
            command.add_argument("--preview", type=int, required=True)
    return parser


def _open(ws, args) -> None:
    result = open_textbook_tree(ws, subject=args.subject, resource=args.resource, book=args.book,
                               chapters=args.chapters, view=args.view, confirm=args.confirm_sources)
    resource = result["resource"]
    print(f"{result['intake_id']}：{MODE_LABELS[result['mode']]}")
    outline = {"toc": "目录索引", "outline": "PDF 书签"}[result["outline_source"]]
    print(f"资料：{resource['title']}（{resource['id']}）；目录来源：{outline}")
    for chapter in result["chapters"]:
        print(f"{chapter['ordinal']}. {chapter['title']}（{chapter['id']}，"
              f"PDF 第 {chapter['page']} 页，{chapter['sections']} 节）")
    print(f"跳过：{result['skipped']} 条；树目标：{result['target']}")
    if result["draft"] is None:
        print("未写入；核对后加 --confirm-sources 开单")
    else:
        print(f"已开单：{result['draft']}")


def _report_verification(result: dict) -> int:
    statuses = set()
    for label, check in result["checks"].items():
        status = check["status"]
        statuses.add(status)
        print(f"{label}: {status}")
        for problem in check["problems"]:
            print(f"  {problem}")
    return 2 if "error" in statuses else int("failed" in statuses)


def _run(args) -> int:
    action = args.action
    if action == "verify":
        return _report_verification(verify_textbook_tree(args.workspace, args.intake_id))
    if action == "land":
        result = land_textbook_tree(args.workspace, args.intake_id)
        if result["already_completed"]:
            print(f"已完成：{args.intake_id}")
            return 0
        return _report_verification(result)
    ws = load_workspace(args.workspace)
    if action == "open":
        _open(ws, args)
    elif action == "preview":
        print(render_preview(preview_textbook_tree(ws, args.intake_id)), end="")
    elif action == "approve":
        approve_textbook_tree(ws, args.intake_id, args.preview)
        print(f"已批准：{args.intake_id} / 预览 {args.preview}")
    elif action == "show":
        print(json.dumps(show_textbook_tree(ws, args.intake_id), ensure_ascii=False, indent=2))
    return 0


def textbook_intake_main(argv: list[str]) -> int:
    try:
        args = _parser().parse_args(argv)
    except SystemExit as exc:
        return 0 if exc.code == 0 else 3
    try:
        return _run(args)
    except TextbookIntakeProblems as exc:
        print(exc, file=sys.stderr)
        return 1
    except (ContractError, OSError, UnicodeError, json.JSONDecodeError) as exc:
        print(exc, file=sys.stderr)
        return 2
