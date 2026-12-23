"""M83 batch selection (contracts/training_selection.md).

Public port: select_batch.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from datetime import date

from ky.models import ContractError
from ky.requirement_graph import Requirement, RequirementGraph
from ky.step_evidence import FrontierReport, RequirementStatus, StepEvidenceLog, locate_frontier

from .model import BatchSelection, RequirementMeta, SelectedItem, _checked_metadata, _positive_int


def _sources(
    report: FrontierReport,
) -> dict[str, tuple[tuple[str, ...], tuple[tuple[str, str], ...]]]:
    targets: dict[str, list[str]] = {}
    solutions: dict[str, list[tuple[str, str]]] = {}
    for target in report.targets:
        for solution in target.solutions:
            for identifier in solution.entries:
                targets.setdefault(identifier, []).append(target.target_id)
                pair = (target.target_id, solution.solution_id)
                solutions.setdefault(identifier, []).append(pair)
    return {key: (tuple(dict.fromkeys(value)), tuple(dict.fromkeys(solutions[key])))
            for key, value in targets.items()}


def _kind(status: RequirementStatus, req: Requirement, verified_points: set[str]) -> str:
    if status.state == "needs_retest":
        return "retest"
    if len(status.failure_dates) >= 2:
        return "focused"
    if req.knowledge_point_id in verified_points:
        return "deepen"
    return "new"


def _why_ready(req: Requirement, kind: str) -> str:
    if req.prerequisites:
        ready = "直接前置已验证：" + "、".join(edge.requirement for edge in req.prerequisites)
    else:
        ready = "无前置入门要求"
    reasons = {
        "retest": "已验证后再次失败，需要复测",
        "focused": "已在至少两个日期失败，需要集中练习",
        "deepen": "同知识点已有其他要求验证，可继续深化",
        "new": "可开始训练",
    }
    return f"{ready}；{reasons[kind]}。"


def _candidates(
    graph: RequirementGraph, report: FrontierReport, metadata: Mapping[str, RequirementMeta],
    min_new_minutes: int | None,
) -> list[SelectedItem]:
    sources = _sources(report)
    statuses = {item.requirement_id: item for item in report.statuses}
    verified_points = {item.knowledge_point_id for item in graph.requirements
                       if item.id in report.verified}
    items = []
    for req in graph.requirements:
        if req.id not in sources:
            continue
        targets, solutions = sources[req.id]
        status = statuses[req.id]
        kind = _kind(status, req, verified_points)
        meta = metadata.get(req.id, RequirementMeta())
        minutes = meta.estimated_minutes
        if min_new_minutes is not None and kind == "new":
            minutes = max(minutes, min_new_minutes)
        items.append(SelectedItem(
            req.id, req.knowledge_point_id, req.action, req.condition, req.pass_anchor,
            kind, status.state, targets, solutions,
            tuple(edge.requirement for edge in req.prerequisites), _why_ready(req, kind),
            meta.frequency, minutes,
        ))
    graph_index = {req.id: index for index, req in enumerate(graph.requirements)}
    return sorted(items, key=lambda item: (
        -len(item.unlocked_targets), -item.frequency, item.estimated_minutes,
        graph_index[item.requirement_id],
    ))


def select_batch(
    graph: RequirementGraph, log: StepEvidenceLog, *,
    target_ids: Collection[str] | None = None, as_of: date | None = None,
    metadata: Mapping[str, RequirementMeta] | None = None,
    max_items: int | None = None, budget_minutes: int | None = None,
    min_new_minutes: int | None = None,
) -> BatchSelection:
    """Select ready requirements deterministically within optional count/time limits."""
    if not isinstance(graph, RequirementGraph):
        raise ContractError("expected a RequirementGraph", "graph")
    if max_items is not None:
        _positive_int(max_items, "max_items")
    if budget_minutes is not None:
        _positive_int(budget_minutes, "budget_minutes")
    if min_new_minutes is not None:
        _positive_int(min_new_minutes, "min_new_minutes")
    checked_meta = _checked_metadata(metadata, graph)
    report = locate_frontier(graph, log, target_ids=target_ids, as_of=as_of)
    selected = []
    skipped = []
    total = 0
    for item in _candidates(graph, report, checked_meta, min_new_minutes):
        if max_items is not None and len(selected) == max_items:
            break
        if budget_minutes is not None and total + item.estimated_minutes > budget_minutes:
            skipped.append(item.requirement_id)
            continue
        selected.append(item)
        total += item.estimated_minutes
    return BatchSelection(
        graph.subject_id, graph.graph_id, graph.revision, as_of,
        tuple(target.target_id for target in report.targets), tuple(selected), total,
        tuple(skipped),
    )
