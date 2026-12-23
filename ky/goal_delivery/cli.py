"""goal_delivery CLI (contracts/goal_delivery.md).

Public port: goal_delivery_main.
"""

import argparse
from dataclasses import asdict
from datetime import date
import json
from pathlib import Path
import sys

from ky.goal_daily import build_day_plan
from ky.goal_delivery.channels import load_channel_candidates
from ky.goal_delivery.month import commit_month_decision, init_subject_stage
from ky.goal_store import load_subject_state
from ky.models import ContractError
from ky.requirement_graph import load_graph
from ky.stage_ladder import load_ladder, load_subject_tree
from ky.training_selection import load_metadata
from ky.workspace import find_workspace, load_workspace

from .deliver import deliver_day, read_daily_sheet, resume_delivery
from .draft import prepare_draft_pack, run_or_collect_draft
from .response import load_response_file, submit_response


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ky goal-delivery")
    commands = parser.add_subparsers(dest="command", required=True)
    init = commands.add_parser("init")
    init.add_argument("--graph", type=Path, required=True)
    init.add_argument("--ladder", type=Path, required=True)
    init.add_argument("--as-of", required=True)
    init.add_argument("--stage-id")
    init.add_argument("--decision-id")
    init.add_argument("--reason", default="初始化科目起始台阶")
    init.add_argument("--workspace")
    plan = commands.add_parser("plan")
    for name in ("graph", "ladder"):
        plan.add_argument(f"--{name}", type=Path, required=True)
    plan.add_argument("--as-of", required=True)
    plan.add_argument("--available-minutes", type=int)
    plan.add_argument("--deadline")
    plan.add_argument("--deadline-mode", choices=("hard", "soft"), default="hard")
    plan.add_argument("--pacing-start")
    plan.add_argument("--buffer-days", type=int)
    plan.add_argument("--meta", type=Path)
    plan.add_argument("--profile-root", type=Path)
    plan.add_argument("--include-channels", action="store_true")
    plan.add_argument("--card-subject")
    plan.add_argument("--card-minutes", type=int, default=None)
    mode = plan.add_mutually_exclusive_group()
    mode.add_argument("--with-draft", action="store_true")
    mode.add_argument("--manual-draft", action="store_true")
    plan.add_argument("--executor")
    plan.add_argument("--workspace")
    show = commands.add_parser("show")
    resume = commands.add_parser("resume")
    respond = commands.add_parser("respond")
    respond.add_argument("--graph", type=Path, required=True)
    respond.add_argument("--response", type=Path, required=True)
    respond.add_argument("--profile-root", type=Path)
    respond.add_argument("--workspace")
    month = commands.add_parser("month")
    month.add_argument("--graph", type=Path, required=True)
    month.add_argument("--ladder", type=Path, required=True)
    month.add_argument("--as-of", required=True)
    month.add_argument("--decision-id", required=True)
    month.add_argument("--veto-reason")
    month.add_argument("--profile-root", type=Path)
    month.add_argument("--confirm", action="store_true")
    month.add_argument("--workspace")
    for command in (init, plan, show, resume, respond, month):
        command.add_argument("--store-root", type=Path, required=True)
        command.add_argument("--subject", required=True)
        command.add_argument("--json", action="store_true")
    for command in (show, resume):
        command.add_argument("--day", required=True)
    for command in (init, plan, resume, respond, month):
        command.add_argument("--landing-root", type=Path)
        command.add_argument("--dry-run", action="store_true")
    return parser


def _day(raw: str, field: str) -> date:
    try:
        value = date.fromisoformat(raw)
    except ValueError as exc:
        raise ContractError("expected an ISO date (YYYY-MM-DD)", field) from exc
    if value.isoformat() != raw:
        raise ContractError("expected an ISO date (YYYY-MM-DD)", field)
    return value


def _json_value(value):
    if isinstance(value, Path):
        return str(value)
    if type(value) is date:
        return value.isoformat()
    raise TypeError(f"cannot serialize {type(value).__name__}")


def _print_json(value) -> None:
    print(json.dumps(value, ensure_ascii=False, default=_json_value))


def _profile_root(args, workspace) -> Path | None:
    if args.profile_root is not None:
        return args.profile_root
    if workspace.learner_profile is not None:
        return workspace.write_target("state.learner_profile")
    return None


def _draft_for_plan(args, workspace, plan):
    pack = prepare_draft_pack(workspace, plan)
    outcome = run_or_collect_draft(
        workspace, plan, pack=pack, executor_override=args.executor, manual_only=args.manual_draft,
    )
    if outcome.status == "accepted":
        return outcome.result, 0
    message = f"草稿 {outcome.status}，回件路径 {outcome.reply_path}"
    print(message, file=sys.stderr)
    for problem in outcome.problems:
        print(f"{problem.code} {problem.field} {problem.hint}", file=sys.stderr)
    if args.json:
        _print_json({
            "plan_id": plan.plan_id, "subject_id": plan.subject_id, "day": plan.as_of,
            "draft_status": outcome.status, "draft_problems": [asdict(p) for p in outcome.problems],
            "reply_path": outcome.reply_path,
        })
    return None, 2


def _init(args) -> int:
    effective_on = _day(args.as_of, "as_of")
    workspace = load_workspace(find_workspace(explicit=args.workspace))
    tree = load_subject_tree(workspace, args.subject)
    graph = load_graph(args.graph, subject_id=args.subject, tree=tree)
    ladder = load_ladder(args.ladder, graph=graph)
    result = init_subject_stage(
        args.store_root, subject_id=args.subject, graph=graph, ladder=ladder,
        effective_on=effective_on, stage_id=args.stage_id, decision_id=args.decision_id,
        reason=args.reason, landing_root=args.landing_root, dry_run=args.dry_run,
    )
    if args.json:
        _print_json({
            "decision_id": result.decision_id, "subject_id": result.subject_id,
            "effective_on": result.effective_on, "stage_id": result.stage_id,
            "event": asdict(result.event), "unit": result.unit.as_text(),
            "done": result.done, "dry_run": result.dry_run,
        })
    else:
        print(f"决议 ID {result.decision_id}")
        print(f"起始台阶 {result.stage_id}")
        print(f"{result.unit.as_text()} {'预演' if result.dry_run else '完成'}")
    return 0


def _plan(args) -> int:
    as_of = _day(args.as_of, "as_of")
    deadline = None if args.deadline is None else _day(args.deadline, "deadline")
    pacing_start = (
        None if args.pacing_start is None else _day(args.pacing_start, "pacing_start")
    )
    workspace = load_workspace(find_workspace(explicit=args.workspace))
    tree = load_subject_tree(workspace, args.subject)
    graph = load_graph(args.graph, subject_id=args.subject, tree=tree)
    ladder = load_ladder(args.ladder, graph=graph)
    state = load_subject_state(
        args.store_root, subject_id=args.subject, graph=graph, ladder=ladder,
        profile_root=_profile_root(args, workspace),
    )
    if deadline is not None and pacing_start is None:
        stage_start = state.decisions[-1].effective_on
        if stage_start <= as_of:
            pacing_start = stage_start
    metadata = None if args.meta is None else load_metadata(args.meta, graph=graph)
    review_items, card_items = ((), ())
    if args.include_channels:
        review_items, card_items = load_channel_candidates(
            workspace, subject_id=args.subject, as_of=as_of,
            card_subject_id=args.card_subject,
            card_minutes=10 if args.card_minutes is None else args.card_minutes,
        )
    plan = build_day_plan(
        graph, ladder, state.evidence_log, state.current_stage_id, as_of=as_of,
        available_minutes=args.available_minutes, metadata=metadata,
        remediation_requirement_ids=state.active_remediation_ids,
        review_items=review_items, card_items=card_items,
        deadline=deadline, deadline_mode=args.deadline_mode,
        pacing_start=pacing_start, buffer_days_override=args.buffer_days,
    )
    draft = None
    if args.with_draft or args.manual_draft:
        draft, code = _draft_for_plan(args, workspace, plan)
        if code:
            return code
    result = deliver_day(args.store_root, plan, draft=draft, landing_root=args.landing_root,
                         dry_run=args.dry_run)
    if args.json:
        _print_json({**asdict(result), "dry_run": args.dry_run})
    else:
        print(f"计划 ID {result.plan_id}")
        print(f"草稿 {result.draft_status}")
        print(f"{'预演任务单' if args.dry_run else '任务单'} {result.paths.sheet_path}")
        print(f"空白回执模板 {result.paths.template_path}")
    return 0


def _show_or_resume(args) -> int:
    day = _day(args.day, "day")
    if args.command == "show":
        sheet = read_daily_sheet(args.store_root, subject_id=args.subject, day=day)
        if args.json:
            _print_json({"subject_id": args.subject, "day": day, "sheet": sheet})
        else:
            print(sheet, end="")
        return 0
    results = resume_delivery(args.store_root, subject_id=args.subject, day=day,
                              landing_root=args.landing_root, dry_run=args.dry_run)
    if args.json:
        _print_json({"dry_run": args.dry_run, "results": [asdict(row) for row in results]})
    else:
        for row in results:
            print(f"{row.unit.as_text()} {'完成' if row.done else '待落盘'}")
            for index, outcome in row.outcomes:
                print(f"  {index} {outcome}")
    return 0


def _respond(args) -> int:
    workspace = load_workspace(find_workspace(explicit=args.workspace))
    tree = load_subject_tree(workspace, args.subject)
    graph = load_graph(args.graph, subject_id=args.subject, tree=tree)
    receipt = load_response_file(args.response, graph=graph)
    result = submit_response(args.store_root, receipt, graph=graph,
                             profile_root=_profile_root(args, workspace),
                             landing_root=args.landing_root, dry_run=args.dry_run)
    if args.json:
        _print_json({**asdict(result), "unit": result.unit.as_text()})
    else:
        print(f"回执 ID {result.response_id}")
        print(f"{result.unit.as_text()} {'预演' if result.dry_run else '完成'}")
        for row in result.evaluations:
            counted = "计入过关" if row.counted_for_pass else "未计入过关"
            suffix = f" {row.reason}" if row.reason else ""
            print(f"  {row.attempt_id} {row.requirement_id} {row.evidence_source} "
                  f"{row.outcome} {counted} {row.state_after}{suffix}")
        print(f"verified {', '.join(result.frontier_verified) or '无'}")
        print(f"needs_retest {', '.join(result.frontier_needs_retest) or '无'}")
    return 0


def _month(args) -> int:
    as_of = _day(args.as_of, "as_of")
    workspace = load_workspace(find_workspace(explicit=args.workspace))
    tree = load_subject_tree(workspace, args.subject)
    graph = load_graph(args.graph, subject_id=args.subject, tree=tree)
    ladder = load_ladder(args.ladder, graph=graph)
    result = commit_month_decision(
        args.store_root, subject_id=args.subject, graph=graph, ladder=ladder, as_of=as_of,
        decision_id=args.decision_id, veto_reason=args.veto_reason, confirm=args.confirm,
        profile_root=_profile_root(args, workspace),
        landing_root=args.landing_root, dry_run=args.dry_run,
    )
    if args.json:
        _print_json({
            "decision_id": result.decision_id, "subject_id": result.subject_id,
            "as_of": result.as_of, "report": asdict(result.report),
            "event": asdict(result.event),
            "unit": result.unit.as_text() if result.unit is not None else None,
            "committed": result.committed, "dry_run": result.dry_run,
        })
    else:
        print(f"决议 ID {result.decision_id}")
        print(
            f"{result.report.old_stage_id} → 推荐 {result.report.recommended_stage_id} / "
            f"最终 {result.report.final_stage_id}"
        )
        print(
            f"推荐决定 {result.report.recommended_decision} / "
            f"最终决定 {result.report.final_decision}"
        )
        if not args.confirm:
            print("仅预览，未落盘；加 --confirm 确认写入")
        elif result.committed:
            print("已确认落盘")
        else:
            print("预演完成，未落盘")
        for line in result.report.rationale:
            print(line)
    return 0


def goal_delivery_main(argv: list[str] | None = None) -> int:
    parser = _parser()
    try:
        args = parser.parse_args(argv)
        if args.command == "plan" and args.executor is not None and not args.with_draft:
            parser.error("--executor requires --with-draft")
        if args.command == "plan" and not args.include_channels:
            if args.card_subject is not None:
                parser.error("--card-subject requires --include-channels")
            if args.card_minutes is not None:
                parser.error("--card-minutes requires --include-channels")
    except SystemExit as exc:
        return 0 if exc.code == 0 else 3
    try:
        if args.command == "init":
            return _init(args)
        if args.command == "plan":
            return _plan(args)
        if args.command == "respond":
            return _respond(args)
        if args.command == "month":
            return _month(args)
        return _show_or_resume(args)
    except (ContractError, OSError, UnicodeError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
