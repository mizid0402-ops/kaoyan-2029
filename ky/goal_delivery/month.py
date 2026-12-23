"""goal_delivery stage initialization and monthly decisions (contracts/goal_delivery.md).

Public ports: init_subject_stage and commit_month_decision.
"""

from datetime import date
from pathlib import Path

from ky.goal_store import (
    StageDecisionEvent, load_subject_state, prepare_stage_decision, resume_goal_unit,
)
from ky.models import ContractError
from ky.requirement_graph import RequirementGraph
from ky.stage_ladder import (
    StageLadder, VetoRequest, build_monthly_report, revise_stage,
)

from .model import InitStageResult, MonthDecisionResult


def init_subject_stage(
    store_root: Path, *, subject_id: str, graph: RequirementGraph,
    ladder: StageLadder, effective_on: date, stage_id: str | None = None,
    decision_id: str | None = None, reason: str = "初始化科目起始台阶",
    landing_root: Path | None = None, dry_run: bool = False,
) -> InitStageResult:
    """Persist the initial stage decision for a subject via M64."""
    if not isinstance(store_root, Path):
        raise ContractError("expected a Path", "store_root")
    if not isinstance(subject_id, str) or not subject_id.strip():
        raise ContractError("expected non-empty text", "subject_id")
    if not isinstance(graph, RequirementGraph):
        raise ContractError("expected a RequirementGraph", "graph")
    if not isinstance(ladder, StageLadder):
        raise ContractError("expected a StageLadder", "ladder")
    if type(effective_on) is not date:
        raise ContractError("expected a date", "effective_on")
    if stage_id is not None and (not isinstance(stage_id, str) or not stage_id.strip()):
        raise ContractError("expected non-empty text or None", "stage_id")
    if decision_id is not None and (not isinstance(decision_id, str) or not decision_id.strip()):
        raise ContractError("expected non-empty text or None", "decision_id")
    if not isinstance(reason, str) or not reason.strip():
        raise ContractError("expected non-empty text", "reason")
    if type(dry_run) is not bool:
        raise ContractError("expected boolean", "dry_run")
    if landing_root is not None and not isinstance(landing_root, Path):
        raise ContractError("expected a Path or None", "landing_root")

    resolved_stage = ladder.stages[0].id if stage_id is None else stage_id
    resolved_decision = f"init-{effective_on.isoformat()}" if decision_id is None else decision_id
    event = StageDecisionEvent(
        1, "stage_decision", resolved_decision, subject_id, graph.graph_id, graph.revision,
        ladder.ladder_id, ladder.revision, effective_on, "init", None, resolved_stage,
        None, None, (), reason,
    )
    unit = prepare_stage_decision(
        store_root, event, graph=graph, ladder=ladder, landing_root=landing_root,
    )
    landing = resume_goal_unit(store_root, unit, landing_root=landing_root, dry_run=dry_run)
    return InitStageResult(resolved_decision, subject_id, effective_on, resolved_stage,
                           event, unit, landing.done, dry_run)


def commit_month_decision(
    store_root: Path, *, subject_id: str, graph: RequirementGraph,
    ladder: StageLadder, as_of: date, decision_id: str,
    veto_reason: str | None = None, confirm: bool = False,
    profile_root: Path | None = None,
    landing_root: Path | None = None, dry_run: bool = False,
) -> MonthDecisionResult:
    """Preview a monthly revision and optionally persist its decision."""
    if not isinstance(store_root, Path):
        raise ContractError("expected a Path", "store_root")
    if not isinstance(subject_id, str) or not subject_id.strip():
        raise ContractError("expected non-empty text", "subject_id")
    if not isinstance(graph, RequirementGraph):
        raise ContractError("expected a RequirementGraph", "graph")
    if not isinstance(ladder, StageLadder):
        raise ContractError("expected a StageLadder", "ladder")
    if type(as_of) is not date:
        raise ContractError("expected a date", "as_of")
    if not isinstance(decision_id, str) or not decision_id.strip():
        raise ContractError("expected non-empty text", "decision_id")
    if veto_reason is not None and (not isinstance(veto_reason, str) or not veto_reason.strip()):
        raise ContractError("expected non-empty text or None", "veto_reason")
    if type(confirm) is not bool:
        raise ContractError("expected boolean", "confirm")
    if profile_root is not None and not isinstance(profile_root, Path):
        raise ContractError("expected a Path or None", "profile_root")
    if type(dry_run) is not bool:
        raise ContractError("expected boolean", "dry_run")
    if landing_root is not None and not isinstance(landing_root, Path):
        raise ContractError("expected a Path or None", "landing_root")

    state = load_subject_state(store_root, subject_id=subject_id, graph=graph, ladder=ladder,
                               profile_root=profile_root)
    revision = revise_stage(
        ladder, graph, state.evidence_log, state.current_stage_id, as_of=as_of,
        veto=VetoRequest(veto_reason) if veto_reason is not None else None,
    )
    report = build_monthly_report(revision)
    event = StageDecisionEvent(
        1, "stage_decision", decision_id, subject_id, graph.graph_id, graph.revision,
        ladder.ladder_id, ladder.revision, as_of, revision.final_decision,
        revision.old_stage_id, revision.final_stage_id, revision.recommended_stage_id,
        revision.recommended_decision,
        revision.remediation_requirement_ids if revision.final_decision == "remediate" else (),
        veto_reason if veto_reason is not None else "；".join(report.rationale),
    )
    if not confirm:
        return MonthDecisionResult(decision_id, subject_id, as_of, report, event, None, False,
                                   dry_run)
    unit = prepare_stage_decision(
        store_root, event, graph=graph, ladder=ladder, landing_root=landing_root,
    )
    landing = resume_goal_unit(store_root, unit, landing_root=landing_root, dry_run=dry_run)
    return MonthDecisionResult(decision_id, subject_id, as_of, report, event, unit,
                               landing.done, dry_run)
