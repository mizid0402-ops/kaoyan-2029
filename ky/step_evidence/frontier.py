"""M82 frontier location (contracts/step_evidence.md).

Public port: locate_frontier.
"""

from __future__ import annotations

from collections.abc import Collection
from datetime import date

from ky.models import ContractError
from ky.requirement_graph import RequirementGraph, Solution, trace

from .assess import replay_requirement
from .model import (
    FrontierReport, SolutionFrontier, StepEvidenceLog, TargetFrontier, validate_records,
)


def _targets(graph: RequirementGraph, target_ids: Collection[str] | None) -> tuple[str, ...]:
    if target_ids is None:
        return tuple(item.id for item in graph.targets)
    if (not isinstance(target_ids, Collection) or isinstance(target_ids, (str, bytes))
            or not target_ids):
        raise ContractError("expected a non-empty collection of target ids", "target_ids")
    known = {item.id for item in graph.targets}
    result = []
    for target in target_ids:
        if not isinstance(target, str) or target not in known:
            raise ContractError(f"unknown target: {target!r}", "target_ids")
        if target not in result:
            result.append(target)
    return tuple(result)


def _reachable(graph: RequirementGraph, solution: Solution) -> set[str]:
    requirements = {item.id: item for item in graph.requirements}
    pending = [edge.requirement for edge in solution.requires]
    reached: set[str] = set()
    while pending:
        current = pending.pop()
        if current in reached:
            continue
        reached.add(current)
        pending.extend(edge.requirement for edge in requirements[current].prerequisites)
    return reached


def locate_frontier(
    graph: RequirementGraph, log: StepEvidenceLog, *,
    target_ids: Collection[str] | None = None, as_of: date | None = None,
) -> FrontierReport:
    """Aggregate evidence and trace each selected target's independent solutions."""
    if not isinstance(graph, RequirementGraph):
        raise ContractError("expected a RequirementGraph", "graph")
    if as_of is not None and type(as_of) is not date:
        raise ContractError("expected a date", "as_of")
    selected = _targets(graph, target_ids)
    checked = validate_records(log, graph)
    statuses = tuple(replay_requirement(checked, item.id, as_of=as_of)
                     for item in graph.requirements)
    states = {item.requirement_id: item.state for item in statuses}
    verified = tuple(item.requirement_id for item in statuses if item.state == "verified")
    retest = tuple(item.requirement_id for item in statuses if item.state == "needs_retest")
    targets = []
    for target_id in selected:
        target = next(item for item in graph.targets if item.id == target_id)
        solutions = []
        for solution, result in zip(target.solutions, trace(graph, target_id, verified=verified)):
            reached = _reachable(graph, solution)
            requirement_states = tuple((item.id, states[item.id]) for item in graph.requirements
                                       if item.id in reached)
            solutions.append(SolutionFrontier(result.solution_id, result.to_learn,
                                              result.entries, requirement_states))
        targets.append(TargetFrontier(target_id, tuple(solutions)))
    return FrontierReport(graph.subject_id, graph.graph_id, graph.revision, verified, retest,
                          statuses, tuple(targets))
