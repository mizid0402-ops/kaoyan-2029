"""M37 source adapter; see contracts/initial_stage.md.

Internal ports: initial_stage_snapshot and validate_initial_stage_sources.
"""

from datetime import date, timedelta
from ky.daily_learning_content import teaching_source_snapshot, validate_teaching_citations
from ky.knowledge import load_knowledge_points
from ky.models import ContractError
from ky.today import load_today
from ky.workspace import Workspace


def initial_stage_snapshot(workspace: Workspace, start: date, end: date) -> dict:
    budgets = {}
    day = start
    while day < end:
        view = load_today(workspace, day)
        budgets[day.isoformat()] = {
            row["subject_id"]: row["new_content_minutes"]
            for row in view["preflight"]["subject_allocation"]
        }
        day += timedelta(days=1)
    subjects = sorted({subject for allocation in budgets.values()
                       for subject, minutes in allocation.items() if minutes > 0})
    points = []
    for subject in subjects:
        if subject not in workspace.knowledge_trees:
            continue
        path = workspace.require(f"reference.knowledge_trees.{subject}")
        try:
            rows = load_knowledge_points(path)
        except (OSError, ValueError, TypeError) as exc:
            raise ContractError(str(exc), path.as_posix()) from exc
        points.extend({"knowledge_point_id": row.knowledge_point_id,
                       "title": row.title, "subject_id": subject,
                       "day_assessable": row.is_day_assessable()}
                      for row in rows)
    materials, texts = teaching_source_snapshot(workspace, subjects)
    blockers = []
    coverage_gaps = []
    for subject in subjects:
        if subject not in workspace.knowledge_trees:
            coverage_gaps.append(f"{subject} 尚未登记知识树。")
        elif not any(row["subject_id"] == subject and row["day_assessable"]
                     for row in points):
            coverage_gaps.append(f"{subject} 没有可用于阶段安排的知识点。")
        if not any(subject in row["subjects"] or "general" in row["subjects"]
                   for row in materials):
            coverage_gaps.append(f"{subject} 暂无可读取的登记教学资料。")
    if not subjects:
        blockers.append("日期范围内没有可用的新学预算。")
    if subjects and not any(row["day_assessable"] for row in points):
        blockers.append("当前预算科目没有可用于阶段安排的知识点。")
    if subjects and not materials:
        blockers.append("当前日期范围没有可读取的登记教学资料。")
    return {"subjects": subjects, "knowledge_points": points,
            "materials": materials, "daily_budget": budgets,
            "available_minutes": _total_budget(budgets), "blockers": blockers,
            "coverage_gaps": coverage_gaps,
            "_source_texts": texts}


def _total_budget(budgets: dict) -> dict[str, int]:
    total = {}
    for allocation in budgets.values():
        for subject, minutes in allocation.items():
            total[subject] = total.get(subject, 0) + minutes
    return total


def validate_initial_stage_sources(items: list[dict], materials: list[dict],
                                   texts: dict[str, str]) -> None:
    entries = [{"subject_id": item["subject_id"], "citations": item["citations"]}
               for item in items]
    validate_teaching_citations(entries, materials, texts)
