"""goal_delivery pure text rendering (contracts/goal_delivery.md).

Public ports: render_daily_markdown and render_response_template.
"""

from collections.abc import Mapping

import yaml

from ky.goal_daily import DayPlan, DeadlinePacing
from ky.models import ContractError

from .draft import LESSON_BLOCK_ORDER, validate_draft_reply


_LESSON_BLOCK_TITLES = {
    "concept": "概念与直觉",
    "principle": "核心原理与步骤",
    "worked_example": "示范例题",
    "transfer_and_pitfalls": "延伸视角与易错点",
}


def _draft_rows(plan: DayPlan, draft: Mapping[str, object] | None) -> dict[str, Mapping]:
    if not isinstance(plan, DayPlan):
        raise ContractError("expected a DayPlan", "plan")
    if draft is None:
        return {}
    problems = validate_draft_reply(draft, plan)
    if problems:
        problem = problems[0]
        raise ContractError(f"{problem.code}: {problem.hint}", f"draft.{problem.field}")
    return {row["requirement_id"]: row for row in draft["items"]}


def _training_lines(item, draft: Mapping | None) -> list[str]:
    spec = item.practice_spec
    lines = [
        f"### {item.requirement_id}", "",
        f"- knowledge_point_id `{item.knowledge_point_id}`",
        f"- channel `{item.channel}`",
        f"- kind `{item.kind}`",
        f"- estimated_minutes {item.estimated_minutes}",
        f"- practice_spec.mode `{spec.mode}`",
        f"- focus_action {spec.focus_action}",
        f"- focus_condition {spec.focus_condition}",
        f"- focus_pass_anchor {spec.focus_pass_anchor}",
    ]
    if spec.probes:
        lines.extend(["", "#### probes", ""])
        for probe in spec.probes:
            lines.extend([
                f"- {probe.requirement_id}（{probe.knowledge_point_id}）",
                f"  - action {probe.action}", f"  - condition {probe.condition}",
                f"  - pass_anchor {probe.pass_anchor}",
            ])
    if draft is None:
        lines.extend(["", "待起草 / 手填", ""])
        return lines
    blocks = {block["id"]: block["content"] for block in draft["lesson_blocks"]}
    for identifier in LESSON_BLOCK_ORDER:
        lines.extend(["", f"#### {_LESSON_BLOCK_TITLES[identifier]}", "", blocks[identifier]])
    for field in ("variant_id", "prompt", "pass_criterion"):
        lines.extend(["", f"#### {field}", "", draft[field]])
    if spec.mode == "diagnostic_split":
        lines.extend(["", "#### probe_prompts", ""])
        for probe in draft["probe_prompts"]:
            lines.extend([f"- {probe['requirement_id']}", "", probe["prompt"], ""])
    lines.append("")
    return lines


def _pacing_lines(pacing: DeadlinePacing) -> list[str]:
    return [
        "## 截止日与进度控速", "",
        f"- 截止日 {pacing.deadline.isoformat()}，模式 `{pacing.mode}`",
        f"- 剩余天数共 {pacing.remaining_total_days} 天，"
        f"推进 {pacing.remaining_plan_days} 天，缓冲 {pacing.buffer_days} 天",
        f"- 剩余未过关要求 {pacing.remaining_requirement_count} 条，"
        f"共 {pacing.remaining_requirement_minutes} 分钟",
        f"- 今日建议时长 {pacing.recommended_daily_minutes} 分钟，"
        f"底线时长 {pacing.min_daily_minutes} 分钟",
        f"- 当前预算来源 `{pacing.budget_source}`，进度状态 `{pacing.pace_status}`，"
        f"缺口/盈余 {pacing.gap_minutes:+d} 分钟（预算减建议）", "",
    ]


def render_daily_markdown(
    plan: DayPlan, *, draft: Mapping[str, object] | None = None,
) -> str:
    """Render budgets, verification exclusions and training in plan order."""
    rows = _draft_rows(plan, draft)
    lines = [
        "# 每日学习任务单", "", f"- 科目 {plan.subject_id}",
        f"- 日期 {plan.as_of.isoformat()}", f"- plan_id `{plan.plan_id}`",
        f"- 当前台阶 {plan.current_stage_id}", "",
    ]
    if plan.deadline_pacing is not None:
        lines.extend(_pacing_lines(plan.deadline_pacing))
    lines.extend([
        "## 四通道预算", "",
        f"总预算 {plan.available_minutes} 分钟，已分配 {plan.total_allocated_minutes} 分钟，"
        f"未用 {plan.unused_minutes} 分钟", "",
    ])
    labels = {"review": "复习", "remediation": "补枝", "mainline": "主线", "cards": "卡片"}
    for channel in plan.channels:
        lines.extend([
            f"### {labels[channel.channel]}（{channel.channel}）", "",
            f"- 分钟 {channel.allocated_minutes}",
            f"- 入选项 {'、'.join(channel.selected_ids) or '无'}",
            f"- 延期项 {'、'.join(channel.deferred_ids) or '无'}", "",
        ])
    lines.extend(["## 被核实门禁排除的未核实目标", "",
                  "、".join(plan.excluded_unchecked_targets) or "无", "",
                  "## 训练项", ""])
    for item in plan.training_items:
        lines.extend(_training_lines(item, rows.get(item.requirement_id)))
    if not plan.training_items:
        lines.extend(["无", ""])
    return "\n".join(lines)


def render_response_template(
    plan: DayPlan, *, draft: Mapping[str, object] | None = None,
    response_id: str | None = None,
) -> str:
    """Render a blank receipt without recording learner activity."""
    rows = _draft_rows(plan, draft)
    if response_id is not None and (not isinstance(response_id, str) or not response_id.strip()):
        raise ContractError("expected non-empty text or None", "response_id")
    identifier = response_id if response_id is not None else f"resp-{plan.as_of.isoformat()}"
    attempts = []
    for index, item in enumerate(plan.training_items, 1):
        spec = item.practice_spec
        attempts.append({
            "id": f"{identifier}-{index}", "requirement_id": item.requirement_id,
            "date": plan.as_of.isoformat(), "evidence_source": "learner_attempt",
            "outcome": "<fill: correct|incorrect|stuck>", "hints_used": False,
            "variant_id": rows.get(item.requirement_id, {}).get("variant_id", "<fill: variant_id>"),
            "variant_relation": spec.pass_gap.required_variant_relation,
            "in_target_context": spec.target_id is not None, "target_id": spec.target_id,
        })
    return yaml.safe_dump({
        "schema_version": 1, "kind": "goal_response", "response_id": identifier,
        "plan_id": plan.plan_id, "subject_id": plan.subject_id, "day": plan.as_of.isoformat(),
        "graph_id": plan.graph_id, "graph_revision": plan.graph_revision, "attempts": attempts,
    }, allow_unicode=True, sort_keys=False, default_flow_style=False)
