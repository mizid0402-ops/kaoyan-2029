"""goal_store records and serialization (contracts/goal_store.md).

Public ports: StageDecisionEvent, ResponseReceipt and GoalSubjectState.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from datetime import date
from typing import Any, Mapping

import yaml

from ky.models import ContractError
from ky.requirement_graph import RequirementGraph
from ky.stage_ladder import StageLadder, validate_ladder_records
from ky.step_evidence import AttemptEvidence, StepEvidenceLog, validate_records

_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")


@dataclass(frozen=True)
class StageDecisionEvent:
    schema_version: int
    kind: str
    decision_id: str
    subject_id: str
    graph_id: str
    graph_revision: int
    ladder_id: str
    ladder_revision: int
    effective_on: date
    decision_kind: str
    from_stage_id: str | None
    to_stage_id: str
    recommended_stage_id: str | None
    recommended_decision: str | None
    remediation_requirement_ids: tuple[str, ...]
    reason: str


@dataclass(frozen=True)
class ResponseReceipt:
    schema_version: int
    kind: str
    response_id: str
    plan_id: str
    subject_id: str
    day: date
    graph_id: str
    graph_revision: int
    attempts: tuple[AttemptEvidence, ...]


@dataclass(frozen=True)
class GoalSubjectState:
    subject_id: str
    current_stage_id: str
    active_remediation_ids: tuple[str, ...]
    decisions: tuple[StageDecisionEvent, ...]
    evidence_log: StepEvidenceLog


def _text(value: object, path: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ContractError("expected non-empty text", path)
    return value


def _identifier(value: object, path: str) -> str:
    text = _text(value, path)
    if not _IDENTIFIER.fullmatch(text) or text in (".", ".."):
        raise ContractError("invalid identifier", path)
    return text


def _strict_date(value: object, path: str) -> date:
    if type(value) is not date:
        raise ContractError("expected a date", path)
    return value


def _positive_int(value: object, path: str) -> int:
    if type(value) is not int or value < 1:
        raise ContractError("expected an integer >= 1", path)
    return value


def _fields(raw: object, keys: tuple[str, ...], path: str) -> Mapping[str, Any]:
    if not isinstance(raw, Mapping):
        raise ContractError("expected a mapping", path)
    for key in raw:
        if not isinstance(key, str) or key not in keys:
            field_path = f"{path}.{key}" if path else str(key)
            raise ContractError("unknown field", field_path)
    for key in keys:
        if key not in raw:
            field_path = f"{path}.{key}" if path else key
            raise ContractError("required field is missing", field_path)
    return raw


def validate_stage_decision_event(
    event: StageDecisionEvent, *, graph: RequirementGraph, ladder: StageLadder,
) -> StageDecisionEvent:
    """Validate one immutable stage decision against its graph and ladder."""
    if not isinstance(event, StageDecisionEvent):
        raise ContractError("expected a StageDecisionEvent", "event")
    if not isinstance(graph, RequirementGraph):
        raise ContractError("expected a RequirementGraph", "graph")
    checked_ladder = validate_ladder_records(ladder, graph)
    if type(event.schema_version) is not int or event.schema_version != 1:
        raise ContractError("expected schema version 1", "event.schema_version")
    if event.kind != "stage_decision":
        raise ContractError("expected 'stage_decision'", "event.kind")
    _identifier(event.decision_id, "event.decision_id")
    _identifier(event.subject_id, "event.subject_id")
    if event.subject_id != graph.subject_id or event.subject_id != checked_ladder.subject_id:
        raise ContractError("does not match graph and ladder subject", "event.subject_id")
    if _text(event.graph_id, "event.graph_id") != graph.graph_id:
        raise ContractError("does not match graph", "event.graph_id")
    if _positive_int(event.graph_revision, "event.graph_revision") != graph.revision:
        raise ContractError("does not match graph", "event.graph_revision")
    if _text(event.ladder_id, "event.ladder_id") != checked_ladder.ladder_id:
        raise ContractError("does not match ladder", "event.ladder_id")
    if _positive_int(event.ladder_revision, "event.ladder_revision") != checked_ladder.revision:
        raise ContractError("does not match ladder", "event.ladder_revision")
    _strict_date(event.effective_on, "event.effective_on")
    if not isinstance(event.reason, str) or not event.reason.strip():
        raise ContractError("expected non-empty text", "event.reason")

    _validate_decision_stages(event, checked_ladder, graph)
    return event


def _validate_decision_stages(
    event: StageDecisionEvent, ladder: StageLadder, graph: RequirementGraph,
) -> None:
    stage_ids = {stage.id for stage in ladder.stages}
    if _text(event.to_stage_id, "event.to_stage_id") not in stage_ids:
        raise ContractError("unknown stage", "event.to_stage_id")
    if not isinstance(event.remediation_requirement_ids, tuple):
        raise ContractError("expected a tuple", "event.remediation_requirement_ids")
    requirement_ids = {item.id for item in graph.requirements}
    if event.decision_kind == "init":
        if event.from_stage_id is not None:
            raise ContractError("expected null for init", "event.from_stage_id")
        if event.recommended_stage_id is not None:
            raise ContractError("expected null for init", "event.recommended_stage_id")
        if event.recommended_decision is not None:
            raise ContractError("expected null for init", "event.recommended_decision")
        if event.remediation_requirement_ids:
            raise ContractError("expected an empty tuple for init",
                                "event.remediation_requirement_ids")
        return

    if event.decision_kind not in ("advance", "hold", "remediate", "veto"):
        raise ContractError("unknown decision kind", "event.decision_kind")
    if _text(event.from_stage_id, "event.from_stage_id") not in stage_ids:
        raise ContractError("unknown stage", "event.from_stage_id")
    if _text(event.recommended_stage_id, "event.recommended_stage_id") not in stage_ids:
        raise ContractError("unknown stage", "event.recommended_stage_id")
    if event.recommended_decision not in ("advance", "hold", "remediate"):
        raise ContractError("unknown recommended decision", "event.recommended_decision")
    seen: set[str] = set()
    for index, requirement_id in enumerate(event.remediation_requirement_ids):
        path = f"event.remediation_requirement_ids[{index}]"
        identifier = _text(requirement_id, path)
        if identifier not in requirement_ids:
            raise ContractError("unknown requirement", path)
        if identifier in seen:
            raise ContractError("duplicate requirement", path)
        seen.add(identifier)
    if event.decision_kind == "remediate":
        if not event.remediation_requirement_ids:
            raise ContractError("expected at least one requirement",
                                "event.remediation_requirement_ids")
    elif event.remediation_requirement_ids:
        raise ContractError("expected an empty tuple for this decision",
                            "event.remediation_requirement_ids")


def validate_response_receipt(
    receipt: ResponseReceipt, *, graph: RequirementGraph,
) -> ResponseReceipt:
    """Validate a response and its M82 attempts against one requirement graph."""
    if not isinstance(receipt, ResponseReceipt):
        raise ContractError("expected a ResponseReceipt", "receipt")
    if not isinstance(graph, RequirementGraph):
        raise ContractError("expected a RequirementGraph", "graph")
    if type(receipt.schema_version) is not int or receipt.schema_version != 1:
        raise ContractError("expected schema version 1", "receipt.schema_version")
    if receipt.kind != "goal_response":
        raise ContractError("expected 'goal_response'", "receipt.kind")
    _identifier(receipt.response_id, "receipt.response_id")
    _text(receipt.plan_id, "receipt.plan_id")
    _identifier(receipt.subject_id, "receipt.subject_id")
    if receipt.subject_id != graph.subject_id:
        raise ContractError("does not match graph", "receipt.subject_id")
    _strict_date(receipt.day, "receipt.day")
    if _text(receipt.graph_id, "receipt.graph_id") != graph.graph_id:
        raise ContractError("does not match graph", "receipt.graph_id")
    if _positive_int(receipt.graph_revision, "receipt.graph_revision") != graph.revision:
        raise ContractError("does not match graph", "receipt.graph_revision")
    if not isinstance(receipt.attempts, tuple) or not receipt.attempts:
        raise ContractError("expected a non-empty tuple", "receipt.attempts")
    log = StepEvidenceLog(1, "step_evidence", graph.subject_id, graph.graph_id,
                          graph.revision, receipt.attempts)
    validate_records(log, graph)
    return receipt


_DECISION_KEYS = (
    "schema_version", "kind", "decision_id", "subject_id", "graph_id", "graph_revision",
    "ladder_id", "ladder_revision", "effective_on", "decision_kind", "from_stage_id",
    "to_stage_id", "recommended_stage_id", "recommended_decision",
    "remediation_requirement_ids", "reason",
)


def _parsed_date(value: object, path: str) -> date:
    if type(value) is date:
        return value
    if not isinstance(value, str) or len(value) != 10:
        raise ContractError("expected an ISO date (YYYY-MM-DD)", path)
    try:
        parsed = date.fromisoformat(value)
    except ValueError as exc:
        raise ContractError("expected an ISO date (YYYY-MM-DD)", path) from exc
    if parsed.isoformat() != value:
        raise ContractError("expected an ISO date (YYYY-MM-DD)", path)
    return parsed


def stage_decision_from_mapping(
    raw: object, *, graph: RequirementGraph, ladder: StageLadder, source: str,
) -> StageDecisionEvent:
    row = _fields(raw, _DECISION_KEYS, source)
    ids = row["remediation_requirement_ids"]
    if not isinstance(ids, list):
        raise ContractError("expected a list", f"{source}.remediation_requirement_ids")
    event = StageDecisionEvent(
        row["schema_version"], row["kind"], row["decision_id"], row["subject_id"],
        row["graph_id"], row["graph_revision"], row["ladder_id"], row["ladder_revision"],
        _parsed_date(row["effective_on"], f"{source}.effective_on"), row["decision_kind"],
        row["from_stage_id"], row["to_stage_id"], row["recommended_stage_id"],
        row["recommended_decision"], tuple(ids), row["reason"],
    )
    try:
        return validate_stage_decision_event(event, graph=graph, ladder=ladder)
    except ContractError as exc:
        if exc.path.startswith("event."):
            raise ContractError(exc.message, f"{source}.{exc.path[6:]}") from exc
        raise


def stage_decision_to_mapping(event: StageDecisionEvent) -> dict[str, object]:
    row = asdict(event)
    row["effective_on"] = event.effective_on.isoformat()
    row["remediation_requirement_ids"] = list(event.remediation_requirement_ids)
    return row

def _serialized_yaml(mapping: Mapping[str, object]) -> bytes:
    return yaml.safe_dump(mapping, allow_unicode=True, sort_keys=False,
                          default_flow_style=False).encode("utf-8")


def stage_decision_bytes(event: StageDecisionEvent) -> bytes:
    return _serialized_yaml(stage_decision_to_mapping(event))
