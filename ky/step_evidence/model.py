"""M82 evidence models and validation (contracts/step_evidence.md).

Public ports: load_log, validate_log, validate_records and the frozen evidence records.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, dataclass
from datetime import date
from pathlib import Path
from typing import Any

from ky.models import ContractError, load_yaml_text
from ky.requirement_graph import RequirementGraph


@dataclass(frozen=True)
class AttemptEvidence:
    id: str
    requirement_id: str
    date: date
    evidence_source: str
    outcome: str
    hints_used: bool
    variant_id: str
    variant_relation: str
    in_target_context: bool
    target_id: str | None


@dataclass(frozen=True)
class StepEvidenceLog:
    schema_version: int
    kind: str
    subject_id: str
    graph_id: str
    graph_revision: int
    attempts: tuple[AttemptEvidence, ...]


@dataclass(frozen=True)
class AttemptAssessment:
    attempt_id: str
    requirement_id: str
    counts_for_pass: bool
    triggers_retest: bool
    ignored_reason: str | None


@dataclass(frozen=True)
class RequirementStatus:
    requirement_id: str
    state: str
    verified_on: date | None
    qualifying_dates: tuple[date, ...]
    qualifying_variants: tuple[str, ...]
    has_target_context: bool
    failure_dates: tuple[date, ...]
    total_attempts: int


@dataclass(frozen=True)
class SolutionFrontier:
    solution_id: str
    to_learn: tuple[str, ...]
    entries: tuple[str, ...]
    requirement_states: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class TargetFrontier:
    target_id: str
    solutions: tuple[SolutionFrontier, ...]


@dataclass(frozen=True)
class FrontierReport:
    subject_id: str
    graph_id: str
    graph_revision: int
    verified: tuple[str, ...]
    needs_retest: tuple[str, ...]
    statuses: tuple[RequirementStatus, ...]
    targets: tuple[TargetFrontier, ...]


_LOG_KEYS = ("schema_version", "kind", "subject_id", "graph_id", "graph_revision", "attempts")
_ATTEMPT_KEYS = (
    "id", "requirement_id", "date", "evidence_source", "outcome", "hints_used",
    "variant_id", "variant_relation", "in_target_context", "target_id",
)


def _fields(raw: object, keys: tuple[str, ...], path: str) -> Mapping[Any, Any]:
    if not isinstance(raw, Mapping):
        raise ContractError("expected a mapping", path)
    prefix = f"{path}." if path else ""
    for key in raw:
        if key not in keys:
            raise ContractError("unknown field", f"{prefix}{key}")
    for key in keys:
        if key not in raw:
            raise ContractError("required field is missing", f"{prefix}{key}")
    return raw


def _text(raw: object, path: str) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise ContractError("expected non-empty text", path)
    return raw


def _choice(raw: object, options: tuple[str, ...], path: str) -> str:
    if not isinstance(raw, str) or raw not in options:
        raise ContractError(f"expected one of {', '.join(options)}", path)
    return raw


def _bool(raw: object, path: str) -> bool:
    if type(raw) is not bool:
        raise ContractError("expected a boolean", path)
    return raw


def _date(raw: object, path: str) -> date:
    if not isinstance(raw, str) or len(raw) != 10:
        raise ContractError("expected an ISO date (YYYY-MM-DD)", path)
    try:
        result = date.fromisoformat(raw)
        if result.isoformat() != raw:
            raise ValueError(raw)
        return result
    except ValueError as exc:
        raise ContractError("expected an ISO date (YYYY-MM-DD)", path) from exc


def _attempt(
    raw: object, path: str, requirement_ids: set[str], target_ids: set[str],
) -> AttemptEvidence:
    row = _fields(raw, _ATTEMPT_KEYS, path)
    requirement = _text(row["requirement_id"], f"{path}.requirement_id")
    if requirement not in requirement_ids:
        raise ContractError(f"unknown requirement: {requirement!r}", f"{path}.requirement_id")
    context = _bool(row["in_target_context"], f"{path}.in_target_context")
    target = row["target_id"]
    if context:
        target = _text(target, f"{path}.target_id")
        if target not in target_ids:
            raise ContractError(f"unknown target: {target!r}", f"{path}.target_id")
    elif target is not None:
        raise ContractError("expected null outside target context", f"{path}.target_id")
    return AttemptEvidence(
        id=_text(row["id"], f"{path}.id"), requirement_id=requirement,
        date=_date(row["date"], f"{path}.date"),
        evidence_source=_choice(row["evidence_source"], (
            "learner_attempt", "published", "assumed", "self_report", "target_final_only",
        ), f"{path}.evidence_source"),
        outcome=_choice(row["outcome"], ("correct", "incorrect", "stuck"), f"{path}.outcome"),
        hints_used=_bool(row["hints_used"], f"{path}.hints_used"),
        variant_id=_text(row["variant_id"], f"{path}.variant_id"),
        variant_relation=_choice(row["variant_relation"], (
            "structurally_distinct", "numeric_only",
        ), f"{path}.variant_relation"), in_target_context=context, target_id=target,
    )


def validate_log(
    raw: object, *, graph: RequirementGraph, source: str = "<step_evidence>",
) -> StepEvidenceLog:
    """Validate parsed evidence against one requirement graph."""
    if not isinstance(graph, RequirementGraph):
        raise ContractError("expected a RequirementGraph", "graph")
    _text(source, "source")
    if not isinstance(raw, Mapping):
        raise ContractError("expected a mapping", source)
    row = _fields(raw, _LOG_KEYS, "")
    if type(row["schema_version"]) is not int or row["schema_version"] != 1:
        raise ContractError("expected schema version 1", "schema_version")
    _choice(row["kind"], ("step_evidence",), "kind")
    for key, expected in (("subject_id", graph.subject_id), ("graph_id", graph.graph_id)):
        if _text(row[key], key) != expected:
            raise ContractError(f"expected {expected!r}", key)
    revision = row["graph_revision"]
    if type(revision) is not int or revision < 1 or revision != graph.revision:
        raise ContractError(f"expected graph revision {graph.revision!r}", "graph_revision")
    if not isinstance(row["attempts"], list):
        raise ContractError("expected a list", "attempts")
    attempts = []
    seen: set[str] = set()
    requirement_ids = {item.id for item in graph.requirements}
    target_ids = {item.id for item in graph.targets}
    for index, item in enumerate(row["attempts"]):
        path = f"attempts[{index}]"
        attempt = _attempt(item, path, requirement_ids, target_ids)
        if attempt.id in seen:
            raise ContractError(f"duplicate id: {attempt.id!r}", f"{path}.id")
        seen.add(attempt.id)
        attempts.append(attempt)
    return StepEvidenceLog(1, "step_evidence", graph.subject_id, graph.graph_id,
                           revision, tuple(attempts))


def load_log(path: Path, *, graph: RequirementGraph) -> StepEvidenceLog:
    """Read and validate one strict UTF-8 YAML evidence log."""
    if not isinstance(path, Path):
        raise ContractError("expected a Path", "path")
    if not isinstance(graph, RequirementGraph):
        raise ContractError("expected a RequirementGraph", "graph")
    source = path.as_posix()
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise ContractError(f"cannot read evidence YAML: {exc}", source) from exc
    try:
        raw = load_yaml_text(text, source=source)
    except ContractError:
        raise
    except ValueError as exc:
        raise ContractError(f"invalid evidence YAML: {exc}", source) from exc
    return validate_log(raw, graph=graph, source=source)


def attempt_mapping(attempt: AttemptEvidence, path: str) -> dict[str, Any]:
    """Convert a typed attempt into the input format used by validation."""
    if not isinstance(attempt, AttemptEvidence):
        raise ContractError("expected an AttemptEvidence", path)
    if type(attempt.date) is not date:
        raise ContractError("expected a date", f"{path}.date")
    row = asdict(attempt)
    row["date"] = attempt.date.isoformat()
    return row


def validate_records(log: StepEvidenceLog, graph: RequirementGraph) -> StepEvidenceLog:
    """Validate frozen records supplied to the assessment ports."""
    if not isinstance(graph, RequirementGraph):
        raise ContractError("expected a RequirementGraph", "graph")
    if not isinstance(log, StepEvidenceLog):
        raise ContractError("expected a StepEvidenceLog", "log")
    if not isinstance(log.attempts, tuple):
        raise ContractError("expected a tuple", "attempts")
    rows = []
    for index, attempt in enumerate(log.attempts):
        rows.append(attempt_mapping(attempt, f"attempts[{index}]"))
    raw = {key: getattr(log, key) for key in _LOG_KEYS if key != "attempts"}
    raw["attempts"] = rows
    return validate_log(raw, graph=graph)
