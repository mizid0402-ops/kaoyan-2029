"""M81 backward tracing (contracts/requirement_graph.md).

Public ports: trace, SolutionTrace.
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from graphlib import TopologicalSorter

from ky.models import ContractError

from .model import Requirement, RequirementGraph, Solution


@dataclass(frozen=True)
class SolutionTrace:
    solution_id: str
    to_learn: tuple[str, ...]
    entries: tuple[str, ...]


def _unverified_requirements(
    solution: Solution, requirements: dict[str, Requirement], verified: set[str],
) -> set[str]:
    reached: set[str] = set()
    pending = [edge.requirement for edge in solution.requires]
    while pending:
        current = pending.pop()
        if current in verified or current in reached:
            continue
        reached.add(current)
        pending.extend(edge.requirement for edge in requirements[current].prerequisites)
    return reached


def _trace_solution(
    solution: Solution, requirements: dict[str, Requirement], verified: set[str],
) -> SolutionTrace:
    reached = _unverified_requirements(solution, requirements, verified)
    dependencies = {
        row.id: tuple(edge.requirement for edge in row.prerequisites
                      if edge.requirement not in verified)
        for row in requirements.values() if row.id in reached
    }
    entries = tuple(req for req, needs in dependencies.items() if not needs)
    file_order = {req: index for index, req in enumerate(dependencies)}
    sorter = TopologicalSorter(dependencies)
    sorter.prepare()
    ordered = []
    while sorter.is_active():
        # Finish a whole layer before unlocking its successors, then break ties by file order.
        ready = sorted(sorter.get_ready(), key=file_order.__getitem__)
        ordered.extend(ready)
        sorter.done(*ready)
    return SolutionTrace(solution.id, tuple(ordered), entries)


def _verified_ids(verified: Collection[str], requirements: dict[str, Requirement]) -> set[str]:
    if not isinstance(verified, Collection) or isinstance(verified, (str, bytes)):
        raise ContractError("expected a collection of requirement ids", "verified")
    result = set()
    for req in verified:
        if not isinstance(req, str) or req not in requirements:
            raise ContractError(f"unknown requirement: {req!r}", "verified")
        result.add(req)
    return result


def trace(
    graph: RequirementGraph, target_id: str, *, verified: Collection[str] = (),
) -> tuple[SolutionTrace, ...]:
    """Trace every solution of a validated graph independently, stopping at verified ids."""
    if not isinstance(graph, RequirementGraph):
        raise ContractError("expected a RequirementGraph", "graph")
    if not isinstance(target_id, str) or not target_id.strip():
        raise ContractError("expected non-empty text", "target_id")
    target = next((row for row in graph.targets if row.id == target_id), None)
    if target is None:
        raise ContractError(f"unknown target: {target_id!r}", "target_id")
    requirements = {row.id: row for row in graph.requirements}
    known = _verified_ids(verified, requirements)
    return tuple(_trace_solution(solution, requirements, known) for solution in target.solutions)
