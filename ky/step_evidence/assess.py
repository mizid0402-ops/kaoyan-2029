"""M82 evidence assessment (contracts/step_evidence.md).

Public ports: assess_attempt, requirement_status.
"""

from __future__ import annotations

from datetime import date
from itertools import combinations, groupby

from ky.models import ContractError
from ky.requirement_graph import RequirementGraph

from .model import (
    AttemptAssessment, AttemptEvidence, RequirementStatus, StepEvidenceLog,
    attempt_mapping, validate_log, validate_records,
)


def _assessment(attempt: AttemptEvidence) -> AttemptAssessment:
    reason = None
    retest = False
    if attempt.evidence_source != "learner_attempt":
        reason = attempt.evidence_source
    elif attempt.outcome in ("incorrect", "stuck"):
        reason = attempt.outcome
        retest = True
    elif attempt.hints_used:
        reason = "hints_used"
    elif attempt.variant_relation == "numeric_only":
        reason = "numeric_only"
    return AttemptAssessment(attempt.id, attempt.requirement_id, reason is None, retest, reason)


def _passes(window: list[AttemptEvidence]) -> bool:
    return any(
        a.date != b.date and a.variant_id != b.variant_id
        and (a.in_target_context or b.in_target_context)
        for a, b in combinations(window, 2)
    )


def requirement_status(
    log: StepEvidenceLog, requirement_id: str, *, graph: RequirementGraph,
    as_of: date | None = None,
) -> RequirementStatus:
    """Replay one graph requirement's validated events in date order."""
    if not isinstance(graph, RequirementGraph):
        raise ContractError("expected a RequirementGraph", "graph")
    if not isinstance(requirement_id, str) or not requirement_id.strip():
        raise ContractError("expected non-empty text", "requirement_id")
    if requirement_id not in {item.id for item in graph.requirements}:
        raise ContractError(f"unknown requirement: {requirement_id!r}", "requirement_id")
    if as_of is not None and type(as_of) is not date:
        raise ContractError("expected a date", "as_of")
    checked = validate_records(log, graph)
    return replay_requirement(checked, requirement_id, as_of=as_of)


def replay_requirement(
    log: StepEvidenceLog, requirement_id: str, *, as_of: date | None = None,
) -> RequirementStatus:
    """Replay one requirement from an already validated evidence log."""
    events = sorted((item for item in log.attempts if item.requirement_id == requirement_id
                     and (as_of is None or item.date <= as_of)), key=lambda item: item.date)
    window: list[AttemptEvidence] = []
    failures: list[date] = []
    state = "unknown"
    verified_on = None
    for day, group in groupby(events, key=lambda item: item.date):
        rows = list(group)
        assessments = [_assessment(item) for item in rows]
        if any(item.triggers_retest for item in assessments):
            failures.append(day)
            if state == "verified":
                state, verified_on = "needs_retest", None
                window.clear()
            elif state == "unknown":
                state = "in_progress"
            continue
        window.extend(item for item, result in zip(rows, assessments) if result.counts_for_pass)
        if state == "unknown" and any(item.evidence_source == "learner_attempt" for item in rows):
            state = "in_progress"
        if state != "verified" and _passes(window):
            state, verified_on = "verified", day
    return RequirementStatus(
        requirement_id, state, verified_on, tuple(sorted({item.date for item in window})),
        tuple(sorted({item.variant_id for item in window})),
        any(item.in_target_context for item in window), tuple(failures),
        sum(item.evidence_source == "learner_attempt" for item in events),
    )


def assess_attempt(
    log: StepEvidenceLog, attempt: AttemptEvidence, *, graph: RequirementGraph,
) -> tuple[StepEvidenceLog, AttemptAssessment, RequirementStatus]:
    """Validate and append an attempt in memory, then report its updated status."""
    if not isinstance(graph, RequirementGraph):
        raise ContractError("expected a RequirementGraph", "graph")
    if not isinstance(log, StepEvidenceLog):
        raise ContractError("expected a StepEvidenceLog", "log")
    if not isinstance(log.attempts, tuple):
        raise ContractError("expected a tuple", "attempts")
    added_raw = attempt_mapping(attempt, f"attempts[{len(log.attempts)}]")
    checked = validate_records(log, graph)
    raw = {
        "schema_version": checked.schema_version, "kind": checked.kind,
        "subject_id": checked.subject_id, "graph_id": checked.graph_id,
        "graph_revision": checked.graph_revision,
        "attempts": [attempt_mapping(row, f"attempts[{index}]")
                     for index, row in enumerate(checked.attempts)],
    }
    raw["attempts"].append(added_raw)
    new_log = validate_log(raw, graph=graph)
    added = new_log.attempts[-1]
    status = requirement_status(new_log, added.requirement_id, graph=graph)
    return new_log, _assessment(added), status
