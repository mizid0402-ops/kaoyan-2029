"""goal_daily read-only CLI (contracts/goal_daily.md).

Public port: goal_daily_main.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date
from pathlib import Path

from ky.models import ContractError
from ky.requirement_graph import load_graph
from ky.stage_ladder import load_ladder, load_subject_tree
from ky.step_evidence import load_log
from ky.training_selection import load_metadata
from ky.workspace import find_workspace, load_workspace

from .model import DayPlan
from .plan import build_day_plan, day_plan_to_mapping


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ky goal-daily")
    commands = parser.add_subparsers(dest="command", required=True)
    plan = commands.add_parser("plan")
    plan.add_argument("--subject", required=True)
    for name in ("graph", "ladder", "evidence"):
        plan.add_argument(f"--{name}", type=Path, required=True)
    plan.add_argument("--current-stage", required=True)
    plan.add_argument("--as-of", required=True)
    plan.add_argument("--available-minutes", type=int)
    plan.add_argument("--deadline")
    plan.add_argument("--deadline-mode", choices=("hard", "soft"), default="hard")
    plan.add_argument("--pacing-start")
    plan.add_argument("--buffer-days", type=int)
    plan.add_argument("--meta", type=Path)
    plan.add_argument("--remediate", nargs="+", action="extend", default=[])
    plan.add_argument("--json", action="store_true")
    plan.add_argument("--workspace")
    return parser


def _day(raw: str, field: str = "as_of") -> date:
    try:
        value = date.fromisoformat(raw)
    except ValueError as exc:
        raise ContractError("expected an ISO date (YYYY-MM-DD)", field) from exc
    if value.isoformat() != raw:
        raise ContractError("expected an ISO date (YYYY-MM-DD)", field)
    return value


def _print_plan(plan: DayPlan) -> None:
    print(f"计划 ID {plan.plan_id}")
    print(f"总预算 {plan.available_minutes} 分钟，已分配 {plan.total_allocated_minutes} 分钟，"
          f"未用 {plan.unused_minutes} 分钟")
    pacing = plan.deadline_pacing
    if pacing is not None:
        print(f"截止日 {pacing.deadline.isoformat()}（{pacing.mode}），"
              f"推进 {pacing.remaining_plan_days} 天，缓冲 {pacing.buffer_days} 天，"
              f"剩余 {pacing.remaining_requirement_count} 条要求"
              f"共 {pacing.remaining_requirement_minutes} 分钟，"
              f"建议 {pacing.recommended_daily_minutes} / 底线 {pacing.min_daily_minutes} 分钟，"
              f"进度 {pacing.pace_status}")
    print(f"排除的未核实目标 {'、'.join(plan.excluded_unchecked_targets) or '无'}")
    labels = {"review": "复习", "remediation": "补枝", "mainline": "主线", "cards": "卡片"}
    for channel in plan.channels:
        print(f"{labels[channel.channel]}（{channel.channel}）分配 {channel.allocated_minutes} 分钟")
        print(f"  入选 {'、'.join(channel.selected_ids) or '无'}")
        print(f"  延期 {'、'.join(channel.deferred_ids) or '无'}")
    print("训练项列表")
    for item in plan.training_items:
        print(f"  {item.requirement_id}（{labels[item.channel]} / {item.kind}）"
              f"{item.estimated_minutes} 分钟，{item.reason}")


def goal_daily_main(argv: list[str] | None = None) -> int:
    try:
        args = _parser().parse_args(argv)
    except SystemExit as exc:
        return 0 if exc.code == 0 else 3
    try:
        as_of = _day(args.as_of)
        deadline = None if args.deadline is None else _day(args.deadline, "deadline")
        pacing_start = (
            None if args.pacing_start is None else _day(args.pacing_start, "pacing_start")
        )
        workspace = load_workspace(find_workspace(explicit=args.workspace))
        tree = load_subject_tree(workspace, args.subject)
        graph = load_graph(args.graph, subject_id=args.subject, tree=tree)
        ladder = load_ladder(args.ladder, graph=graph)
        log = load_log(args.evidence, graph=graph)
        metadata = None if args.meta is None else load_metadata(args.meta, graph=graph)
        plan = build_day_plan(
            graph, ladder, log, args.current_stage, as_of=as_of,
            available_minutes=args.available_minutes, metadata=metadata,
            remediation_requirement_ids=args.remediate,
            deadline=deadline, deadline_mode=args.deadline_mode,
            pacing_start=pacing_start, buffer_days_override=args.buffer_days,
        )
        if args.json:
            print(json.dumps(day_plan_to_mapping(plan), ensure_ascii=False))
        else:
            _print_plan(plan)
        return 0
    except ContractError as exc:
        print(str(exc) if exc.path else f"workspace: {exc.message}", file=sys.stderr)
        return 2
