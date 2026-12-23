"""M36 daily generation input; see contracts/daily_learning_content.md.

Public ports: daily_input_data and build_daily_input. No model calls or active
learning writes occur here; the M36 learning view supplies the budget and evidence.
"""

from copy import deepcopy
from datetime import date
from typing import Any
from uuid import uuid4

from ky.lesson_blocks import (
    freeze_stage_lesson_layouts, load_stage_lesson_layouts, resolve_lesson_layouts,
    stage_key_parts, task_blocks,
)
from ky.workspace import Workspace

from .common import check_day, child_path
from .learning_view import load_learning_view
from .sources import knowledge_catalog, material_catalog
from .storage import write_once


def stage_context(plan: dict | None, history: list[dict]) -> tuple[str | None, list[dict]]:
    if not plan:
        return None, []
    phase = plan["current_phase"]
    key = plan.get("stage_key") or "/".join(str(value) for value in (
        plan["session_id"], plan.get("stage_plan_revision", 1), phase["index"], phase["start"],
    ))
    items = deepcopy(phase["content"])
    for index, item in enumerate(items):
        # A reissued or supplement task copies a quantity its source day already
        # allocated; counting it again would subtract the same allocation twice.
        # validate_tasks skips the same saved tasks when it checks the remaining
        # quantity, so both sides must agree (§3.5).
        allocated = sum(
            task["quantity"] for entry in history if entry["stage_key"] == key
            for task in entry["tasks"]
            if task["stage_item_index"] == index
            and "reissue_of" not in task and "supplement_of" not in task
        )
        item["remaining_quantity"] = max(0, item["quantity"] - allocated)
    return key, items


def _daily_input_snapshot(
    workspace: Workspace, day: date, *, preview: bool = False,
    exclude_current_content: bool = False,
) -> tuple[dict[str, Any], dict[str, str], dict[str, Any]]:
    """Build input and retain complete source text for same-operation validation."""
    check_day(workspace, day)
    view = load_learning_view(workspace, day)
    learning = view.get("learning_context") or {"notes": [], "diagnostics": None}
    diagnostic = learning.get("diagnostics") or {}
    all_history = _all_content_history(workspace, day, view.get("daily_content"))
    history = [entry for entry in all_history if date.fromisoformat(entry["date"]) < day]
    plan = learning.get("active_learning_stage") or diagnostic.get("active_stage_plan")
    if plan is None:
        from ky.initial_stage import active_learning_stage

        plan = active_learning_stage(workspace, as_of=day)
    stage_history = [entry for entry in all_history
                     if not exclude_current_content or entry["date"] != day.isoformat()]
    key, items = stage_context(plan, stage_history)
    budget = {row["subject_id"]: row["new_content_minutes"]
              for row in view["preflight"]["subject_allocation"]}
    stage_subjects = {item["subject_id"] for item in items}
    subjects = [
        subject for subject, minutes in budget.items()
        if minutes > 0 and (preview or not items or subject in stage_subjects)
    ]
    points = knowledge_catalog(workspace, subjects)
    materials, sources, source_texts = material_catalog(workspace, subjects)
    blockers = _blockers(
        subjects, items, materials, key, points, workspace,
        require_stage=not preview,
    )
    vocabulary_reviews = _vocabulary_reviews(workspace, day, view)
    # Read the continuation records once: the same relation feeds the saved input and the
    # reissue check (defect list 2). blocker_codes mirror blockers one to one so callers never
    # have to match message text (defect list 3).
    continuation_registered, continuation = _continuation_snapshot(workspace, key)
    blocker_codes = ["other"] * len(blockers)
    outline_context = {}
    if workspace.stage_outlines is not None and not preview:
        from ky.stage_outline import daily_outline_context

        outline = daily_outline_context(workspace, day, key)
        outline_context = {"stage_outline": outline}
        if key is not None and outline is None and view.get("daily_content") is None:
            blockers.append("当前教学阶段尚无当天大纲，请先准备并采用分日阶段大纲。")
            blocker_codes.append("stage_outline_day_missing")
    layouts = None
    if not preview and key is not None:
        layouts = _stage_layouts(workspace, key, all_history)
    return ({
        "budget": budget, "stage_key": key, "stage_items": items,
        "subject_features": {
            subject: list(workspace.subject_profiles[subject].features)
            for subject in subjects if subject in workspace.subject_profiles
        },
        **({"stage_source_kind": "self_report"}
           if plan and plan.get("source_kind") == "self_report" else {}),
        "knowledge_points": points, "materials": materials, "sources": sources,
        "learning_context": learning,
        "previous_contents": [_history_content(entry) for entry in history],
        **outline_context,
        **({"lesson_layouts": layouts} if layouts is not None else {}),
        **({"stage_continuation": continuation} if continuation else {}),
        **({"vocabulary_reviews": vocabulary_reviews} if vocabulary_reviews else {}),
        "blockers": blockers,
        **({"blocker_codes": blocker_codes} if continuation_registered else {}),
    }, source_texts, view)


def _stage_layouts(workspace: Workspace, key: str, history: list[dict]) -> dict | None:
    if workspace.stage_lesson_layouts is None:
        return None
    saved = load_stage_lesson_layouts(workspace, key)
    if saved is not None:
        return saved["subjects"]
    if workspace.lesson_block_library is None or any(row["stage_key"] == key for row in history):
        # P2-2: registering the library must not change an in-progress legacy stage (Q1).
        return None
    latest = max((row for row in history if row["stage_key"] is not None),
                 key=lambda row: row["date"], default=None)
    if latest is not None:
        previous_key = latest["stage_key"]
        plan, revision, _ = stage_key_parts(key)
        previous_plan, previous_revision, _ = stage_key_parts(previous_key)
        if plan == previous_plan and revision != previous_revision:
            # P2-2: a revision continues the previous format, even if it was legacy (Q2).
            previous = load_stage_lesson_layouts(workspace, previous_key)
            return previous["subjects"] if previous is not None else None
    return resolve_lesson_layouts(workspace)


def freeze_new_layouts(workspace: Workspace, context: dict[str, Any]) -> None:
    """Freeze the definitions already selected for the input package (P2-2)."""
    if "lesson_layouts" not in context:
        return
    key = context["stage_key"]
    if load_stage_lesson_layouts(workspace, key) is None:
        freeze_stage_lesson_layouts(workspace, key, context["lesson_layouts"])


def _continuation_snapshot(workspace: Workspace, key: str | None) -> tuple[bool, dict | None]:
    """(any continuation registered, the table of stages absorbed into key or None)."""
    from ky.initial_stage import stage_continuations

    records = stage_continuations(workspace)
    relation = None
    for record in records:
        if key is not None and "absorbs" in record and record["stage_key"] == key:
            relation = {"root_key": key, "absorbs": record["absorbs"]}
    return bool(records), relation


def _vocabulary_reviews(workspace, day, view):
    session = view["preflight"].get("review_session")
    if session is not None:
        return [group["vocabulary_review"] for group in session["groups"]
                if group["vocabulary"] and group["minutes"] > 0]
    if workspace.vocabulary_review is None:
        return []
    from ky.vocabulary_review import select_review_cards

    minutes_by_subject = {}
    for item in view["preflight"]["selected"]:
        subject = item["subject_id"]
        profile = workspace.subject_profiles.get(subject)
        if profile and "vocabulary" in profile.features:
            minutes_by_subject[subject] = (
                minutes_by_subject.get(subject, 0) + item["estimated_minutes"]
            )
    return [select_review_cards(workspace, subject, day, minutes)
            for subject, minutes in minutes_by_subject.items()]


def _history_content(entry: dict) -> dict:
    tasks = []
    for task in entry["tasks"]:
        row = {name: task[name] for name in (
            "title", "subject_id", "knowledge_point_ids", "quantity", "stage_item_index",
        )}
        if "vocabulary_words" in task:
            row["vocabulary_words"] = task["vocabulary_words"]
        for block in task_blocks(task):
            if block.get("card_format") == "vocabulary_v1":
                row["vocabulary_cards"] = block["payload"]["cards"]
        tasks.append(row)
    return {"date": entry["date"], "tasks": tasks}


def _all_content_history(workspace: Workspace, day: date,
                         current_content: dict | None) -> list[dict]:
    root = workspace.daily_learning_content
    if root is None or not root.exists():
        return []
    from .storage import load_daily_content

    entries = [current_content] if current_content is not None else []
    for path in sorted(root.glob("*.json")):
        try:
            entry_day = date.fromisoformat(path.stem)
        except ValueError as exc:
            from ky.models import ContractError
            raise ContractError("invalid content filename", path.as_posix()) from exc
        if entry_day == day:
            continue
        content = load_daily_content(workspace, entry_day)
        if content is not None:
            entries.append(content)
    return entries


def daily_input_data(workspace: Workspace, day: date) -> dict[str, Any]:
    """Build a deterministic, readable teaching input without creating files."""
    return _daily_input_snapshot(workspace, day)[0]


def _blockers(subjects, items, materials, stage_key, points, workspace,
              *, require_stage: bool = True) -> list[str]:
    blockers = []
    if require_stage and stage_key is None:
        blockers.append("尚无已确认的阶段学习安排，请先由 AI 准备并确认阶段内容。")
    if not subjects:
        blockers.append("今天没有可用的新学预算。")
    for subject in subjects:
        if subject not in workspace.knowledge_trees:
            blockers.append(f"{subject} 尚未登记知识树。")
        elif not any(row["subject_id"] == subject and row["day_assessable"] for row in points):
            blockers.append(f"{subject} 没有可用于每日学习的知识点。")
    for subject in subjects:
        if not any(subject in row["subjects"] or "general" in row["subjects"] for row in materials):
            blockers.append(f"{subject} 尚无可读取的登记教学资料。")
    if require_stage and items and not any(item["remaining_quantity"] for item in items):
        blockers.append("当前阶段的内容已全部投放，请先核对学习记录并确认后续安排。")
    return blockers


def build_daily_input(workspace: Workspace, day: date) -> dict[str, Any]:
    """Save the input in staging; the model receives a complete proposal contract."""
    context, _source_texts, _view = _daily_input_snapshot(workspace, day)
    identifier = uuid4().hex
    package = {"schema_version": 1, "kind": "daily_learning_input", "input_id": identifier,
               "date": day.isoformat(), "context": context}
    root = child_path(workspace.write_target("staging"), "daily_learning_content")
    path = child_path(root, f"input--{identifier}.json")
    freeze_new_layouts(workspace, context)
    write_once(path, package)
    return {**package, "path": path.as_posix()}
