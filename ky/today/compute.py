"""M33 calculations from loaded contexts; see ``contracts/today.md`` §1.

Public ports: calculate_preflight, build_review_questions, pick_review_questions.
"""

from __future__ import annotations

from datetime import date
from typing import Any, Mapping, Sequence

from ky.freeze import FreezeStatus
from ky.knowledge import KnowledgePointError
from ky.models import ContractError, KaoyanConfig, ReviewItem, load_config
from ky.schedule.budget import allocate_new_content
from ky.schedule.completion import CompletionError, CompletionEvent
from ky.schedule.review_clip import ReviewPolicy, preflight_to_mapping, select_daily_reviews
from ky.today.questions import QuestionPick
from ky.workspace import Workspace

__all__ = ["build_review_questions", "calculate_preflight", "pick_review_questions"]


def calculate_preflight(
    config: KaoyanConfig, items: tuple, day: date, usage: Mapping[str, int],
    policy: ReviewPolicy, freeze: FreezeStatus, budget: Any,
    *, session=None,
) -> tuple[Any, tuple, dict[str, Any]]:
    """Calculate M9 result, allocations, and the exact ``preflight --json`` mapping."""
    clip_kwargs: dict[str, Any] = {}
    if freeze.frozen:
        clip_kwargs["daily_minutes_override"] = 0
    elif budget.total_source in {"availability", "timetable", "base"}:
        clip_kwargs["daily_minutes_override"] = budget.total_minutes
    if not freeze.frozen and budget.subject_review_quotas is not None:
        clip_kwargs["subject_review_quotas"] = budget.subject_review_quotas
    allocation_policy = (
        {"floor_policy": "drop_when_short"}
        if freeze.frozen or budget.total_source in {"availability", "timetable", "base"}
        else {}
    )
    result = select_daily_reviews(
        config, items, day, seven_day_usage=dict(usage), policy=policy, **clip_kwargs,
    )
    allocations = allocate_new_content(
        config, result.new_learning_minutes, **allocation_policy,
    )
    payload = preflight_to_mapping(config, result, allocations)
    if session is not None:
        from ky.review_sessions import project_review_session

        payload["review_session"] = project_review_session(session, result.selected)
    if freeze.frozen:
        from ky.freeze import freeze_to_mapping
        payload["freeze"] = freeze_to_mapping(freeze)
    return result, allocations, payload


def build_review_questions(
    workspace, items, bank_path, bank, completions, check_sources=None,
    *, config=None, plan_store=None,
) -> list[dict[str, Any]]:
    """Construct M31's CLI question records from loaded review and history context.

    ``config`` / ``plan_store`` select by-round picking when ``question_levels`` is enabled
    (M50-A1); both are ignored when ``check_sources`` was already loaded by the caller.
    """
    from ky.question_bank import load_question_bank
    from ky.today.questions import load_review_question_sources, review_question_records

    active_bank = load_question_bank(bank_path) if bank_path is not None and bank is None else bank
    if check_sources is None:
        check_sources = load_review_question_sources(
            workspace, items, completions, config=config, plan_store=plan_store,
        )
    return review_question_records(
        items, bank_path, active_bank, completions,
        check_sources, check_sources["outlines"],
    )


def pick_review_questions(
    workspace: Workspace, items: Sequence[ReviewItem], *, day: date,
    config: KaoyanConfig | None = None, pending: Sequence[CompletionEvent] = (),
) -> tuple[QuestionPick, ...]:
    """Pick as in M33 today, also accounting for any unpersisted completion events."""
    from ky.question_bank import load_question_bank
    from ky.schedule.completion_store import CompletionStore
    from ky.today.questions import load_review_question_sources, review_question_picks

    if not isinstance(workspace, Workspace):
        raise ContractError("expected a Workspace", "workspace")
    if type(day) is not date:
        raise ContractError("expected a date", "day")
    if not isinstance(pending, Sequence) or isinstance(pending, (str, bytes)):
        raise ContractError("expected a completion event sequence", "pending")
    for index, event in enumerate(pending):
        if not isinstance(event, CompletionEvent):
            raise ContractError("expected a CompletionEvent", f"pending[{index}]")
    if not items:
        return ()
    if config is None:
        config = load_config(workspace.require("settings.exam_config"))
    bank_path = (workspace.write_target("state.question_bank")
                 if workspace.question_bank is not None else None)
    bank = load_question_bank(bank_path) if bank_path is not None else ()
    plans_root = workspace.write_target("state.plans")
    # The M10 completion files suffice here. M50 reads resets separately when enabled.
    paths = sorted(path for path in plans_root.rglob("completion--*.yaml") if path.is_file())
    try:
        completions = CompletionStore(plans_root).read_sources(paths, {})
    except CompletionError as exc:
        raise ContractError(str(exc), exc.path) from exc
    except OSError as exc:
        # An unreadable history file is not "no history": picking would reuse questions.
        # A mid-read I/O error may carry no filename; name the history directory then (r3).
        path = exc.filename if exc.filename is not None else str(plans_root)
        raise ContractError(f"cannot read completion history: {exc}", path) from exc
    completions.extend(pending)
    try:
        sources = load_review_question_sources(workspace, items, completions, config=config)
    except KnowledgePointError as exc:
        raise ContractError(str(exc), exc.path) from exc
    return review_question_picks(items, bank_path, bank, completions, sources)
