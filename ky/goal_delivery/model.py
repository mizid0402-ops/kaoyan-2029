"""goal_delivery records (contracts/goal_delivery.md).

Public ports: DeliveryPaths, DeliveryResult, AttemptEvaluation, ResponseSubmissionResult,
InitStageResult and MonthDecisionResult.
"""

from dataclasses import dataclass
from datetime import date
from pathlib import Path

from ky.stage_ladder import MonthlyReport
from ky.goal_store import StageDecisionEvent
from ky.unit_landing import UnitKey


@dataclass(frozen=True)
class DeliveryPaths:
    day_dir: Path
    plan_path: Path
    sheet_path: Path
    template_path: Path
    draft_path: Path | None


@dataclass(frozen=True)
class DeliveryResult:
    plan_id: str
    subject_id: str
    day: date
    plan_unit: UnitKey
    delivery_unit: UnitKey
    paths: DeliveryPaths
    draft_status: str
    draft_problems: tuple[str, ...]


@dataclass(frozen=True)
class AttemptEvaluation:
    attempt_id: str
    requirement_id: str
    evidence_source: str
    outcome: str
    counted_for_pass: bool
    state_after: str
    reason: str


@dataclass(frozen=True)
class ResponseSubmissionResult:
    response_id: str
    plan_id: str
    subject_id: str
    day: date
    unit: UnitKey
    done: bool
    dry_run: bool
    evaluations: tuple[AttemptEvaluation, ...]
    frontier_verified: tuple[str, ...]
    frontier_needs_retest: tuple[str, ...]


@dataclass(frozen=True)
class InitStageResult:
    decision_id: str
    subject_id: str
    effective_on: date
    stage_id: str
    event: StageDecisionEvent
    unit: UnitKey
    done: bool
    dry_run: bool


@dataclass(frozen=True)
class MonthDecisionResult:
    decision_id: str
    subject_id: str
    as_of: date
    report: MonthlyReport
    event: StageDecisionEvent
    unit: UnitKey | None
    committed: bool
    dry_run: bool
