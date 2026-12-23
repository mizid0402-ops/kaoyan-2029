"""M83 practice specification (contracts/training_selection.md).

Public port: practice_spec.
"""

from __future__ import annotations

from datetime import date

from ky.models import ContractError
from ky.requirement_graph import Edge, RequirementGraph
from ky.step_evidence import (
    RequirementStatus, StepEvidenceLog, requirement_status, validate_records,
)

from .model import DiagnosticProbe, PassGap, PracticeSpec


def _mode(
    status: RequirementStatus, has_prerequisites: bool, unverified: tuple[Edge, ...],
) -> tuple[str, str]:
    identifier = status.requirement_id
    has_failure = bool(status.failure_dates) or status.state == "needs_retest"
    if status.state == "verified":
        return "verified", identifier
    if has_failure and has_prerequisites:
        if not unverified:
            return "combination", identifier
        if len(unverified) == 1:
            return "single_point", unverified[0].requirement
        return "diagnostic_split", identifier
    if status.state == "needs_retest":
        return "retest", identifier
    if has_failure:
        return "single_point", identifier
    return "advance", identifier


def _pass_gap(log: StepEvidenceLog, status: RequirementStatus, as_of: date | None) -> PassGap:
    variants = tuple(dict.fromkeys(
        attempt.variant_id for attempt in log.attempts
        if attempt.requirement_id == status.requirement_id
        and (as_of is None or attempt.date <= as_of)
    ))
    verified = status.state == "verified"
    remaining = 0 if verified else max(0, 2 - len(status.qualifying_dates))
    needs_context = False if verified else not status.has_target_context
    return PassGap(remaining, needs_context, False, "structurally_distinct", variants,
                   status.qualifying_dates)


def _reason(mode: str) -> str:
    return {
        "verified": "要求已验证。",
        "combination": "全部直接前置已验证，当前要求仍失败，练习前置的组合运用。",
        "single_point": "失败后先补足当前单点或唯一未验证直接前置的过关证据。",
        "diagnostic_split": "当前要求失败且多个直接前置未验证，逐项诊断以区分原因。",
        "retest": "无前置要求在验证后再次失败，需要复测。",
        "advance": "当前要求未失败且未验证，继续推进并补足过关证据。",
    }[mode]


def practice_spec(
    graph: RequirementGraph, log: StepEvidenceLog, requirement_id: str, *,
    target_id: str | None = None, as_of: date | None = None,
) -> PracticeSpec:
    """Describe the next practice and evidence gap without generating exercises."""
    if not isinstance(graph, RequirementGraph):
        raise ContractError("expected a RequirementGraph", "graph")
    if as_of is not None and type(as_of) is not date:
        raise ContractError("expected a date", "as_of")
    checked_log = validate_records(log, graph)
    requirements = {item.id: item for item in graph.requirements}
    if not isinstance(requirement_id, str) or requirement_id not in requirements:
        raise ContractError("unknown requirement", "requirement_id")
    if target_id is not None and (
        not isinstance(target_id, str) or target_id not in {item.id for item in graph.targets}
    ):
        raise ContractError("unknown target", "target_id")
    req = requirements[requirement_id]
    status = requirement_status(checked_log, requirement_id, graph=graph, as_of=as_of)
    statuses = {edge.requirement: requirement_status(
        checked_log, edge.requirement, graph=graph, as_of=as_of,
    ) for edge in req.prerequisites}
    verified = tuple(edge.requirement for edge in req.prerequisites
                     if statuses[edge.requirement].state == "verified")
    unverified = tuple(edge for edge in req.prerequisites
                       if statuses[edge.requirement].state != "verified")
    mode, focus_id = _mode(status, bool(req.prerequisites), unverified)
    probes = ()
    if mode == "diagnostic_split":
        probes = tuple(DiagnosticProbe(
            edge.requirement, requirements[edge.requirement].knowledge_point_id,
            requirements[edge.requirement].action, requirements[edge.requirement].condition,
            requirements[edge.requirement].pass_anchor, statuses[edge.requirement].state, edge.why,
        ) for edge in unverified)
    focus = requirements[focus_id]
    focus_status = status if focus_id == requirement_id else statuses[focus_id]
    return PracticeSpec(
        graph.subject_id, graph.graph_id, graph.revision, as_of, requirement_id, target_id,
        mode, focus_id, focus.knowledge_point_id, focus.action, focus.condition, focus.pass_anchor,
        focus_status.state, verified, probes, _pass_gap(checked_log, focus_status, as_of),
        _reason(mode),
    )
