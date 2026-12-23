"""M85 monthly revision (contracts/stage_ladder.md).

Public ports: StepAssessment, StageRevision, MonthlyReport, SubjectRevisionResult,
MonthRevision, revise_stage, build_monthly_report, load_subject_tree, revise_subjects.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING

from ky.knowledge import LearnableTree, learnable_tree, load_knowledge_points
from ky.models import ContractError
from ky.requirement_graph import RequirementGraph, load_graph
from ky.step_evidence import StepEvidenceLog, load_log, requirement_status, validate_records

if TYPE_CHECKING:
    from ky.workspace import Workspace

from .model import (RepresentativeQuestion, StageLadder, SubjectRevisionInput, VetoRequest,
                    load_ladder, validate_ladder_records)


@dataclass(frozen=True)
class StepAssessment:
    requirement_id: str
    state: str
    measured: bool
    passed: bool
    has_target_context: bool
    qualifying_dates: tuple[date, ...]
    failure_dates: tuple[date, ...]
    persistent_failure: bool
    representative_questions: tuple[RepresentativeQuestion, ...]


@dataclass(frozen=True)
class StageRevision:
    subject_id: str
    ladder_id: str
    ladder_revision: int
    graph_id: str
    graph_revision: int
    as_of: date
    old_stage_id: str
    recommended_decision: str
    recommended_stage_id: str
    final_decision: str
    final_stage_id: str
    next_stage_id: str | None
    at_top: bool
    assessments: tuple[StepAssessment, ...]
    blocking_prerequisites: tuple[StepAssessment, ...]
    unmeasured_requirement_ids: tuple[str, ...]
    missing_requirement_ids: tuple[str, ...]
    remediation_requirement_ids: tuple[str, ...]
    veto: VetoRequest | None
    stage_basis: str
    stage_inference_note: str | None


@dataclass(frozen=True)
class MonthlyReport:
    subject_id: str
    as_of: date
    old_stage_id: str
    recommended_stage_id: str
    final_stage_id: str
    recommended_decision: str
    final_decision: str
    at_top: bool
    basis: str
    inference_note: str | None
    capable_count: int
    required_count: int
    capable_requirement_ids: tuple[str, ...]
    missing_requirement_ids: tuple[str, ...]
    blocking_prerequisite_ids: tuple[str, ...]
    unmeasured_requirement_ids: tuple[str, ...]
    remediation_requirement_ids: tuple[str, ...]
    veto_reason: str | None
    rationale: tuple[str, ...]


@dataclass(frozen=True)
class SubjectRevisionResult:
    subject_id: str
    status: str
    report: MonthlyReport | None
    error_path: str | None
    error_message: str | None


@dataclass(frozen=True)
class MonthRevision:
    as_of: date
    subjects: tuple[SubjectRevisionResult, ...]


def _assessment(
    requirement_id: str, log: StepEvidenceLog, graph: RequirementGraph, day: date,
    representatives: tuple[RepresentativeQuestion, ...],
) -> StepAssessment:
    status = requirement_status(log, requirement_id, graph=graph, as_of=day)
    return StepAssessment(requirement_id, status.state, status.total_attempts > 0,
                          status.state == "verified", status.has_target_context,
                          status.qualifying_dates, status.failure_dates,
                          status.state in ("in_progress", "needs_retest")
                          and len(status.failure_dates) >= 2, representatives)


def _prerequisite_ids(
    graph: RequirementGraph, explicit: tuple[str, ...],
) -> tuple[str, ...]:
    requirements = {item.id: item for item in graph.requirements}
    reached = set(explicit)
    pending = list(explicit)
    while pending:
        current = pending.pop()
        for edge in requirements[current].prerequisites:
            if edge.requirement not in reached:
                reached.add(edge.requirement)
                pending.append(edge.requirement)
    explicit_ids = set(explicit)
    return tuple(item.id for item in graph.requirements
                 if item.id in reached and item.id not in explicit_ids)


def revise_stage(
    ladder: StageLadder, graph: RequirementGraph, log: StepEvidenceLog,
    current_stage_id: str, *, as_of: date, veto: VetoRequest | None = None,
) -> StageRevision:
    """Assess current stage requirements and recommend a monthly decision."""
    if not isinstance(graph, RequirementGraph):
        raise ContractError("expected a RequirementGraph", "graph")
    if type(as_of) is not date:
        raise ContractError("expected a date", "as_of")
    if veto is not None and (not isinstance(veto, VetoRequest)
                             or not isinstance(veto.reason, str) or not veto.reason.strip()):
        raise ContractError("expected a veto with non-empty reason", "veto")
    checked_ladder = validate_ladder_records(ladder, graph)
    checked_log = validate_records(log, graph)
    stage_index = next((i for i, item in enumerate(checked_ladder.stages)
                        if item.id == current_stage_id), None)
    if stage_index is None:
        raise ContractError("unknown current stage", "current_stage_id")
    current = checked_ladder.stages[stage_index]
    explicit_ids = tuple(item.requirement_id for item in current.required_steps)
    representatives = {item.requirement_id: item.representative_questions
                       for item in current.required_steps}
    explicit = tuple(_assessment(item, checked_log, graph, as_of, representatives[item])
                     for item in explicit_ids)
    prerequisite_ids = _prerequisite_ids(graph, explicit_ids)
    prerequisites = tuple(_assessment(item, checked_log, graph, as_of, ())
                          for item in prerequisite_ids)
    blocking = tuple(item for item in prerequisites if not item.passed)
    unmeasured = tuple(
        item.requirement_id for item in explicit + prerequisites if not item.measured
    )
    missing = tuple(item.requirement_id for item in explicit if not item.passed)
    remediation = tuple(item.requirement_id for item in explicit + prerequisites
                        if item.persistent_failure)
    next_stage = None
    at_top = False
    if remediation:
        decision, recommended = "remediate", current.id
    elif not missing and not blocking:
        decision = "advance"
        if stage_index + 1 < len(checked_ladder.stages):
            next_stage = checked_ladder.stages[stage_index + 1].id
            recommended = next_stage
        else:
            recommended, at_top = current.id, True
    else:
        decision, recommended = "hold", current.id
    final_decision = "veto" if veto is not None else decision
    final_stage = current.id if veto is not None else recommended
    return StageRevision(checked_ladder.subject_id, checked_ladder.ladder_id,
                         checked_ladder.revision, graph.graph_id, graph.revision, as_of,
                         current.id, decision, recommended, final_decision, final_stage,
                         next_stage, at_top, explicit, blocking, unmeasured, missing,
                         remediation, veto, current.basis, current.inference_note)


def build_monthly_report(revision: StageRevision) -> MonthlyReport:
    """Build a deterministic summary from a stage revision."""
    if not isinstance(revision, StageRevision):
        raise ContractError("expected a StageRevision", "revision")
    capable = tuple(item.requirement_id for item in revision.assessments if item.passed)
    required = len(revision.assessments)
    labels = [f"本级 capable/required：{len(capable)}/{required}"]
    labels.append(f"缺失项：{', '.join(revision.missing_requirement_ids) or '无'}")
    labels.append("隐含前置阻塞：" + (
        ", ".join(item.requirement_id for item in revision.blocking_prerequisites) or "无"))
    labels.append(f"未测范围：{', '.join(revision.unmeasured_requirement_ids) or '无'}")
    labels.append(f"补枝要求：{', '.join(revision.remediation_requirement_ids) or '无'}")
    if revision.at_top:
        labels.append("已到当前台阶顶端")
    if revision.stage_basis == "inferred":
        labels.append(f"推断依据：{revision.stage_inference_note}")
    if revision.veto is not None:
        labels.append(f"用户否决理由：{revision.veto.reason}")
    rationale = tuple(labels)
    return MonthlyReport(revision.subject_id, revision.as_of, revision.old_stage_id,
                         revision.recommended_stage_id, revision.final_stage_id,
                         revision.recommended_decision, revision.final_decision,
                         revision.at_top, revision.stage_basis, revision.stage_inference_note,
                         len(capable), required, capable, revision.missing_requirement_ids,
                         tuple(item.requirement_id for item in revision.blocking_prerequisites),
                         revision.unmeasured_requirement_ids,
                         revision.remediation_requirement_ids,
                         None if revision.veto is None else revision.veto.reason, rationale)


def load_subject_tree(workspace: Workspace, subject: str) -> LearnableTree:
    """Load a registered subject tree for both single and multi-subject revision."""
    from ky.workspace import Workspace

    if not isinstance(workspace, Workspace):
        raise ContractError("expected a Workspace", "workspace")
    if not isinstance(subject, str) or not subject.strip():
        raise ContractError("expected non-empty text", "subject")
    key = f"reference.knowledge_trees.{subject}"
    try:
        path = workspace.require(key)
        profile = workspace.subject_profiles[subject]
    except KeyError as exc:
        raise ContractError(f"subject not registered: {subject!r}", key) from exc
    grammar = profile.tree_grammar
    if grammar is None:
        raise ContractError("subject tree grammar is not registered",
                            f"subjects.{subject}.tree_grammar")
    try:
        return learnable_tree(load_knowledge_points(path), grammar)
    except ValueError as exc:
        raise ContractError(str(exc), key) from exc


def _revise_one(
    item: SubjectRevisionInput, day: date, workspace: Workspace,
) -> SubjectRevisionResult:
    graph = load_graph(item.graph_path, subject_id=item.subject_id,
                       tree=load_subject_tree(workspace, item.subject_id))
    ladder = load_ladder(item.ladder_path, graph=graph)
    log = load_log(item.evidence_path, graph=graph)
    revision = revise_stage(ladder, graph, log, item.current_stage_id,
                            as_of=day, veto=item.veto)
    return SubjectRevisionResult(item.subject_id, "ok", build_monthly_report(revision), None, None)


def revise_subjects(
    subjects: Sequence[SubjectRevisionInput], *, as_of: date,
    workspace: Workspace | Path | None = None,
) -> MonthRevision:
    """Revise each subject independently, retaining errors beside successful reports."""
    if not isinstance(subjects, Sequence) or isinstance(subjects, (str, bytes)):
        raise ContractError("expected a sequence", "subjects")
    if type(as_of) is not date:
        raise ContractError("expected a date", "as_of")
    from ky.workspace import Workspace, load_workspace

    if workspace is not None and not isinstance(workspace, (Workspace, Path)):
        raise ContractError("expected Workspace, Path, or None", "workspace")
    seen: set[str] = set()
    for index, item in enumerate(subjects):
        prefix = f"subjects[{index}]"
        if not isinstance(item, SubjectRevisionInput):
            raise ContractError("expected a SubjectRevisionInput", prefix)
        for field, value in (("subject_id", item.subject_id),
                             ("current_stage_id", item.current_stage_id)):
            if not isinstance(value, str) or not value.strip():
                raise ContractError("expected non-empty text", f"{prefix}.{field}")
        for field in ("ladder_path", "graph_path", "evidence_path"):
            if not isinstance(getattr(item, field), Path):
                raise ContractError("expected a Path", f"{prefix}.{field}")
        if item.veto is not None and (
            not isinstance(item.veto, VetoRequest)
            or not isinstance(item.veto.reason, str)
            or not item.veto.reason.strip()
        ):
            raise ContractError("expected a veto with non-empty reason", f"{prefix}.veto")
        if item.subject_id in seen:
            raise ContractError("duplicate subject", f"subjects[{index}].subject_id")
        seen.add(item.subject_id)
    loaded = workspace if isinstance(workspace, Workspace) else load_workspace(workspace)
    results = []
    for item in subjects:
        try:
            results.append(_revise_one(item, as_of, loaded))
        except (ContractError, OSError, ValueError) as exc:
            path = exc.path if isinstance(exc, ContractError) else None
            message = exc.message if isinstance(exc, ContractError) else str(exc)
            results.append(SubjectRevisionResult(item.subject_id, "error", None, path, message))
    return MonthRevision(as_of, tuple(results))
