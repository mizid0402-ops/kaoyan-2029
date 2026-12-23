"""goal_daily pure planning (contracts/goal_daily.md).

Public ports: build_day_plan and day_plan_to_mapping.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import asdict
from datetime import date

from ky.models import ContractError
from ky.requirement_graph import RequirementGraph, trace
from ky.stage_ladder import StageDefinition, StageLadder, validate_ladder_records
from ky.step_evidence import StepEvidenceLog, requirement_status, validate_records
from ky.training_selection import (
    RequirementMeta, practice_spec, select_batch, validate_metadata,
)

from .model import ChannelBudget, ChannelItem, DayPlan, DeadlinePacing, PlannedTrainingItem


def _text(value: object, path: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ContractError("expected non-empty text", path)


def _minutes(value: object, path: str) -> None:
    if type(value) is not int or value < 1:
        raise ContractError("expected an integer >= 1", path)


def _sequence(value: object, path: str) -> None:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes, bytearray)):
        raise ContractError("expected a non-text sequence", path)


def _metadata(
    metadata: Mapping[str, RequirementMeta] | None, graph: RequirementGraph,
) -> dict[str, RequirementMeta]:
    if metadata is None:
        return {}
    if not isinstance(metadata, Mapping):
        raise ContractError("expected a mapping", "metadata")
    known = {req.id for req in graph.requirements}
    rows = {}
    for key, value in metadata.items():
        path = f"metadata.{key}"
        if not isinstance(key, str) or key not in known:
            raise ContractError("unknown requirement", path)
        if not isinstance(value, RequirementMeta):
            raise ContractError("expected a RequirementMeta", path)
        rows[key] = asdict(value)
    try:
        return validate_metadata({
            "schema_version": 1, "kind": "training_metadata", "subject_id": graph.subject_id,
            "graph_id": graph.graph_id, "graph_revision": graph.revision, "requirements": rows,
        }, graph=graph)
    except ContractError as exc:
        path = exc.path.replace("requirements.", "metadata.", 1)
        raise ContractError(exc.message, path) from exc


def _remediation_ids(identifiers: Sequence[str], graph: RequirementGraph) -> None:
    _sequence(identifiers, "remediation_requirement_ids")
    known = {req.id for req in graph.requirements}
    seen = set()
    for index, identifier in enumerate(identifiers):
        path = f"remediation_requirement_ids[{index}]"
        _text(identifier, path)
        if identifier not in known:
            raise ContractError("unknown requirement", path)
        if identifier in seen:
            raise ContractError("duplicate requirement", path)
        seen.add(identifier)


def _channel_items(items: Sequence[ChannelItem], path: str) -> None:
    _sequence(items, path)
    seen = set()
    for index, item in enumerate(items):
        item_path = f"{path}[{index}]"
        if not isinstance(item, ChannelItem):
            raise ContractError("expected a ChannelItem", item_path)
        _text(item.item_id, f"{item_path}.item_id")
        _text(item.source_module, f"{item_path}.source_module")
        _minutes(item.estimated_minutes, f"{item_path}.estimated_minutes")
        if item.item_id in seen:
            raise ContractError("duplicate item id", f"{item_path}.item_id")
        seen.add(item.item_id)


def _targets(
    graph: RequirementGraph, stage: StageDefinition,
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    identifiers = dict.fromkeys(question.target_id for step in stage.required_steps
                                for question in step.representative_questions)
    targets = {target.id: target for target in graph.targets}
    checked, excluded = [], []
    for identifier in identifiers:
        destination = checked if targets[identifier].verification == "checked" else excluded
        destination.append(identifier)
    return tuple(checked), tuple(excluded)


def _allocate_items(
    channel: str, items: Sequence[ChannelItem], remaining: int,
) -> tuple[ChannelBudget, tuple[ChannelItem, ...]]:
    selected, deferred = [], []
    allocated = 0
    for item in items:
        if item.estimated_minutes <= remaining:
            selected.append(item)
            allocated += item.estimated_minutes
            remaining -= item.estimated_minutes
        else:
            deferred.append(item.item_id)
    return (ChannelBudget(channel, allocated, tuple(item.item_id for item in selected),
                          tuple(deferred)), tuple(selected))


def _remediation(
    graph: RequirementGraph, log: StepEvidenceLog, identifiers: Sequence[str],
    targets: tuple[str, ...], metadata: Mapping[str, RequirementMeta],
    remaining: int, as_of: date,
) -> tuple[ChannelBudget, tuple[PlannedTrainingItem, ...]]:
    requirements = {req.id: req for req in graph.requirements}
    coverage = {tid: {req for solution in trace(graph, tid) for req in solution.to_learn}
                for tid in targets}
    items, deferred = [], []
    allocated = 0
    for identifier in identifiers:
        if requirement_status(log, identifier, graph=graph, as_of=as_of).state == "verified":
            continue
        minutes = metadata.get(identifier, RequirementMeta()).estimated_minutes
        if minutes > remaining:
            deferred.append(identifier)
            continue
        target_id = next((tid for tid in targets if identifier in coverage[tid]), None)
        spec = practice_spec(graph, log, identifier, target_id=target_id, as_of=as_of)
        items.append(PlannedTrainingItem(
            "remediation", identifier, requirements[identifier].knowledge_point_id,
            "remediation", minutes, spec.reason, spec,
        ))
        allocated += minutes
        remaining -= minutes
    return (ChannelBudget("remediation", allocated, tuple(item.requirement_id for item in items),
                          tuple(deferred)), tuple(items))


def _mainline(
    graph: RequirementGraph, log: StepEvidenceLog, targets: tuple[str, ...],
    metadata: Mapping[str, RequirementMeta], remediation: ChannelBudget,
    remaining: int, as_of: date, min_new_minutes: int | None,
) -> tuple[ChannelBudget, tuple[PlannedTrainingItem, ...]]:
    if not targets or remaining == 0:
        return ChannelBudget("mainline", 0, (), ()), ()
    batch = select_batch(graph, log, target_ids=targets, metadata=metadata,
                         budget_minutes=remaining, as_of=as_of, min_new_minutes=min_new_minutes)
    already_selected = set(remediation.selected_ids)
    items = []
    for item in batch.items:
        if item.requirement_id in already_selected:
            continue
        target_id = item.unlocked_targets[0] if item.unlocked_targets else None
        spec = practice_spec(graph, log, item.requirement_id, target_id=target_id, as_of=as_of)
        items.append(PlannedTrainingItem(
            "mainline", item.requirement_id, item.knowledge_point_id, item.kind,
            item.estimated_minutes, item.why_ready, spec,
        ))
    deferred = tuple(req for req in batch.skipped_over_budget if req not in already_selected)
    return (ChannelBudget("mainline", sum(item.estimated_minutes for item in items),
                          tuple(item.requirement_id for item in items), deferred), tuple(items))


def _remaining_requirements(
    graph: RequirementGraph, log: StepEvidenceLog, targets: tuple[str, ...],
    remediation_ids: Sequence[str], metadata: Mapping[str, RequirementMeta],
    as_of: date, min_new_minutes: int | None,
) -> tuple[int, int]:
    candidates = [req for tid in targets for solution in trace(graph, tid)
                  for req in solution.to_learn]
    candidates.extend(remediation_ids)
    count, minutes = 0, 0
    for identifier in dict.fromkeys(candidates):
        state = requirement_status(log, identifier, graph=graph, as_of=as_of).state
        if state == "verified":
            continue
        effective_minutes = metadata.get(identifier, RequirementMeta()).estimated_minutes
        if min_new_minutes is not None and state == "unknown":
            effective_minutes = max(effective_minutes, min_new_minutes)
        count += 1
        minutes += effective_minutes
    return count, minutes


def _align5(minutes: int) -> int:
    return 0 if minutes <= 0 else ((minutes + 4) // 5) * 5


def _skipped_days(log: StepEvidenceLog, pacing_start: date, as_of: date) -> int:
    elapsed = (as_of - pacing_start).days
    active = {attempt.date for attempt in log.attempts if pacing_start <= attempt.date < as_of}
    return max(0, elapsed - len(active))


def _resolve_buffer_days(
    deadline: date, mode: str, as_of: date, total_days: int, log: StepEvidenceLog,
    pacing_start: date | None, buffer_days_override: int | None,
) -> tuple[int, int]:
    # User 2026-12-18 D1=A / D2=A: fixed initial buffer pool with skip deduction.
    if mode == "hard":
        if buffer_days_override is not None:
            buffer_days = min(buffer_days_override, total_days - 1)
            return total_days - buffer_days, buffer_days
        if pacing_start is not None:
            initial_total = (deadline - pacing_start).days + 1
            initial_buffer = initial_total - max(1, (2 * initial_total) // 3)
            skipped = _skipped_days(log, pacing_start, as_of)
            buffer_days = min(max(0, initial_buffer - skipped), total_days - 1)
            return total_days - buffer_days, buffer_days
        plan_days = max(1, (2 * total_days) // 3)
        return plan_days, total_days - plan_days
    if buffer_days_override is not None:
        return total_days, buffer_days_override
    if pacing_start is not None:
        initial_total = (deadline - pacing_start).days + 1
        initial_buffer = (initial_total + 1) // 2
        skipped = _skipped_days(log, pacing_start, as_of)
        return total_days, max(0, initial_buffer - skipped)
    return total_days, (total_days + 1) // 2


def _deadline_pacing(
    deadline: date, mode: str, as_of: date, available_minutes: int | None,
    requirement_count: int, requirement_minutes: int, channel_overhead: int,
    log: StepEvidenceLog, pacing_start: date | None, buffer_days_override: int | None,
) -> DeadlinePacing:
    total_days = (deadline - as_of).days + 1
    plan_days, buffer_days = _resolve_buffer_days(
        deadline, mode, as_of, total_days, log, pacing_start, buffer_days_override,
    )
    raw_plan = (requirement_minutes + plan_days - 1) // plan_days
    raw_min = (requirement_minutes + total_days - 1) // total_days
    recommended = _align5(raw_plan) + channel_overhead
    minimum = _align5(raw_min) + channel_overhead
    source = "deadline_auto" if available_minutes is None else "explicit"
    resolved = max(1, recommended) if available_minutes is None else available_minutes
    if resolved >= recommended:
        status = "on_track"
    elif resolved >= minimum:
        status = "tight"
    else:
        status = "over_budget"
    return DeadlinePacing(
        deadline, mode, total_days, plan_days, buffer_days, requirement_count,
        requirement_minutes, recommended, minimum, source, status, resolved - recommended,
    )


def build_day_plan(
    graph: RequirementGraph, ladder: StageLadder, log: StepEvidenceLog, current_stage_id: str,
    *, as_of: date, available_minutes: int | None = None,
    metadata: Mapping[str, RequirementMeta] | None = None,
    remediation_requirement_ids: Sequence[str] = (),
    review_items: Sequence[ChannelItem] = (), card_items: Sequence[ChannelItem] = (),
    min_new_minutes: int | None = 15,
    deadline: date | None = None,
    deadline_mode: str = "hard",
    pacing_start: date | None = None,
    buffer_days_override: int | None = None,
) -> DayPlan:
    """Allocate review, remediation, mainline and cards in V2=A priority order."""
    if not isinstance(graph, RequirementGraph):
        raise ContractError("expected a RequirementGraph", "graph")
    ladder = validate_ladder_records(ladder, graph)
    log = validate_records(log, graph)
    _text(current_stage_id, "current_stage_id")
    stage = next((stage for stage in ladder.stages if stage.id == current_stage_id), None)
    if stage is None:
        raise ContractError("unknown stage", "current_stage_id")
    if type(as_of) is not date:
        raise ContractError("expected a date", "as_of")
    if deadline_mode not in ("hard", "soft"):
        raise ContractError("expected 'hard' or 'soft'", "deadline_mode")
    if deadline is not None:
        if type(deadline) is not date:
            raise ContractError("expected a date", "deadline")
        if deadline < as_of:
            raise ContractError("deadline must be on or after as_of", "deadline")
    if pacing_start is not None:
        if type(pacing_start) is not date:
            raise ContractError("expected a date", "pacing_start")
        if pacing_start > as_of:
            raise ContractError("pacing_start must be on or before as_of", "pacing_start")
    if buffer_days_override is not None:
        if type(buffer_days_override) is not int or buffer_days_override < 0:
            raise ContractError("expected a non-negative integer", "buffer_days_override")
    if deadline is None or available_minutes is not None:
        _minutes(available_minutes, "available_minutes")
    if min_new_minutes is not None:
        _minutes(min_new_minutes, "min_new_minutes")
    checked_meta = _metadata(metadata, graph)
    _remediation_ids(remediation_requirement_ids, graph)
    _channel_items(review_items, "review_items")
    _channel_items(card_items, "card_items")
    checked, excluded = _targets(graph, stage)
    pacing = None
    if deadline is not None:
        count, minutes = _remaining_requirements(
            graph, log, checked, remediation_requirement_ids, checked_meta, as_of, min_new_minutes,
        )
        overhead = sum(item.estimated_minutes for item in (*review_items, *card_items))
        pacing = _deadline_pacing(
            deadline, deadline_mode, as_of, available_minutes, count, minutes, overhead,
            log, pacing_start, buffer_days_override,
        )
        if available_minutes is None:
            available_minutes = max(1, pacing.recommended_daily_minutes)
    return _allocate_day_plan(
        graph, ladder, log, current_stage_id, as_of, available_minutes, checked_meta,
        remediation_requirement_ids, review_items, card_items, min_new_minutes,
        checked, excluded, pacing,
    )


def _allocate_day_plan(
    graph: RequirementGraph, ladder: StageLadder, log: StepEvidenceLog, current_stage_id: str,
    as_of: date, available_minutes: int, checked_meta: Mapping[str, RequirementMeta],
    remediation_requirement_ids: Sequence[str], review_items: Sequence[ChannelItem],
    card_items: Sequence[ChannelItem], min_new_minutes: int | None,
    checked: tuple[str, ...], excluded: tuple[str, ...], pacing: DeadlinePacing | None,
) -> DayPlan:
    review, review_selected = _allocate_items("review", review_items, available_minutes)
    remaining = available_minutes - review.allocated_minutes
    remediation, remediation_items = _remediation(
        graph, log, remediation_requirement_ids, checked, checked_meta, remaining, as_of,
    )
    remaining -= remediation.allocated_minutes
    mainline, mainline_items = _mainline(
        graph, log, checked, checked_meta, remediation, remaining, as_of, min_new_minutes,
    )
    remaining -= mainline.allocated_minutes
    cards, card_selected = _allocate_items("cards", card_items, remaining)
    channels = (review, remediation, mainline, cards)
    total = sum(channel.allocated_minutes for channel in channels)
    plan_id = (f"{graph.subject_id}:{as_of.isoformat()}:{graph.graph_id}@r{graph.revision}:"
               f"{ladder.ladder_id}@r{ladder.revision}:{current_stage_id}")
    return DayPlan(
        plan_id, graph.subject_id, as_of, graph.graph_id, graph.revision,
        ladder.ladder_id, ladder.revision, current_stage_id, available_minutes, total,
        available_minutes - total, checked, excluded, channels, review_selected,
        card_selected, remediation_items + mainline_items, pacing,
    )


def _mapping_value(value: object) -> object:
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, dict):
        return {key: _mapping_value(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [_mapping_value(item) for item in value]
    return value


def day_plan_to_mapping(plan: DayPlan) -> dict[str, object]:
    """Return a detached JSON-ready mapping, including nested practice specifications."""
    if not isinstance(plan, DayPlan):
        raise ContractError("expected a DayPlan", "plan")
    values = asdict(plan)
    if plan.deadline_pacing is None:
        del values["deadline_pacing"]
    return {key: _mapping_value(value) for key, value in values.items()}
