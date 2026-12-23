"""M35 diagnostics CLI; see ``contracts/diagnostics.md`` section 9."""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict
from pathlib import Path
from typing import Any

from ky.diagnostics.common import get_session
from ky.diagnostics.port import (
    active_stage_plan, build_diagnostic_input, create_session, diagnostic_context,
    record_answers, submit_paper, submit_result, submit_stage_plan,
)
from ky.models import ContractError
from ky.workspace import load_workspace


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="py -3.12 -m ky diagnostic")
    commands = parser.add_subparsers(dest="command", required=True)
    start = commands.add_parser("start")
    start.add_argument("--kind", choices=("initial", "monthly"), required=True)
    start.add_argument("--exam-task", required=True)
    start.add_argument("--target-date", required=True)
    start.add_argument("--phase-start", required=True)
    start.add_argument("--phase-end", required=True)
    start.add_argument("--available-minutes", required=True, type=int)
    start.add_argument("--self-study", default="")
    start.add_argument("--created-on", required=True)
    start.add_argument("--subject", action="append")
    start.add_argument("--question-count", type=int)
    start.add_argument("--previous-session")
    _common(start)
    inp = commands.add_parser("input")
    inp.add_argument("--session", required=True)
    inp.add_argument("--as-of", required=True)
    _common(inp)
    paper = commands.add_parser("submit-paper")
    paper.add_argument("--session", required=True)
    paper.add_argument("--from-staging", required=True)
    _common(paper)
    answer = commands.add_parser("answer")
    answer.add_argument("--session", required=True)
    answer.add_argument("--from-file", required=True)
    answer.add_argument("--recorded-on", required=True)
    _common(answer)
    result = commands.add_parser("submit-result")
    result.add_argument("--session", required=True)
    result.add_argument("--revision", required=True, type=int)
    result.add_argument("--from-staging", required=True)
    _common(result)
    stage = commands.add_parser("submit-stage-plan")
    stage.add_argument("--session", required=True)
    stage.add_argument("--confirmed", action="store_true")
    stage.add_argument("--from-staging", required=True)
    _common(stage)
    active = commands.add_parser("active-stage-plan")
    active.add_argument("--as-of", required=True)
    _common(active)
    status = commands.add_parser("status")
    status.add_argument("--session", required=True)
    _common(status)
    context = commands.add_parser("context")
    context.add_argument("--session")
    context.add_argument("--as-of", required=True)
    _common(context)
    return parser


def _common(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--workspace")
    parser.add_argument("--json", action="store_true")


def _read_answers(path: str) -> dict[str, str]:
    file_path = Path(path)
    try:
        value = json.loads(file_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ContractError(f"cannot read answer file: {exc}", file_path.as_posix()) from exc
    if not isinstance(value, dict) or any(
            not isinstance(key, str) or not isinstance(answer, str)
            for key, answer in value.items()):
        raise ContractError("answer file must map question ids to text", file_path.as_posix())
    return value


def _payload(value: Any, as_json: bool) -> None:
    if hasattr(value, "__dataclass_fields__"):
        value = asdict(value)
    if as_json:
        print(json.dumps(value, ensure_ascii=False, sort_keys=True))
    else:
        print(value)


def _run(args: argparse.Namespace) -> Any:
    workspace = load_workspace(args.workspace)
    if args.command == "start":
        return create_session(
            workspace, kind=args.kind, exam_task=args.exam_task,
            target_date=args.target_date, phase_start=args.phase_start,
            phase_end=args.phase_end, available_minutes=args.available_minutes,
            self_study_text=args.self_study, created_on=args.created_on,
            subjects=args.subject, question_count=args.question_count,
            previous_session_id=args.previous_session,
        )
    if args.command == "input":
        path, digest = build_diagnostic_input(workspace, args.session, as_of=args.as_of)
        return {"path": path.as_posix(), "input_hash": digest}
    if args.command == "submit-paper":
        return submit_paper(workspace, args.session, args.from_staging)
    if args.command == "answer":
        return record_answers(
            workspace, args.session, _read_answers(args.from_file),
            recorded_on=args.recorded_on,
        )
    if args.command == "submit-result":
        return submit_result(workspace, args.session, args.from_staging,
                             revision=args.revision)
    if args.command == "submit-stage-plan":
        return submit_stage_plan(workspace, args.session, args.from_staging,
                                 confirmed=args.confirmed)
    if args.command == "active-stage-plan":
        return active_stage_plan(workspace, as_of=args.as_of)
    if args.command == "status":
        return get_session(workspace, args.session)[1]
    if args.command == "context":
        return diagnostic_context(workspace, args.session, as_of=args.as_of)
    raise ContractError("unknown diagnostic command", "command")


def diagnostic_main(argv: list[str]) -> int:
    """Run one M35 command; return 0, 2 for contract failure, or 3 for usage."""
    try:
        args = _parser().parse_args(argv)
    except SystemExit as exc:
        return 0 if exc.code == 0 else 3
    try:
        result = _run(args)
    except (ContractError, OSError, UnicodeError) as exc:
        print(f"diagnostic: error: {exc}", file=sys.stderr)
        return 2
    _payload(result, args.json)
    return 0
