"""learner_profile records and validation (contracts/learner_profile.md).

Public records: ProfileContextFact, SubjectFacts, ProfileSourceView, ProfileView,
and RecordAttemptsResult.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, fields
from datetime import date

from ky.models import ContractError
from ky.step_evidence import StepEvidenceLog
from ky.unit_landing import UnitKey


@dataclass(frozen=True)
class ProfileContextFact:
    schema_version: int
    kind: str
    fact_id: str
    subject_id: str
    context_kind: str
    recorded_on: date
    source: str
    text: str


@dataclass(frozen=True)
class SubjectFacts:
    subject_id: str
    as_of: date
    evidence_logs: tuple[StepEvidenceLog, ...]
    contexts: tuple[ProfileContextFact, ...]


@dataclass(frozen=True)
class ProfileSourceView:
    source_id: str
    kind: str
    status: str
    summary: dict[str, object]


@dataclass(frozen=True)
class ProfileView:
    subject_id: str
    as_of: date
    facts: SubjectFacts
    sources: tuple[ProfileSourceView, ...]


@dataclass(frozen=True)
class RecordAttemptsResult:
    subject_id: str
    graph_id: str
    graph_revision: int
    added_ids: tuple[str, ...]
    existing_ids: tuple[str, ...]
    unit: UnitKey
    done: bool
    dry_run: bool
    evidence_log: StepEvidenceLog


def _identifier(value: object, path: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", value):
        raise ContractError("expected an ID matching [A-Za-z0-9][A-Za-z0-9_.-]*", path)
    return value


def _day(value: object, path: str) -> date:
    if type(value) is not date:
        raise ContractError("expected a date", path)
    return value


def _validate_fact(fact: ProfileContextFact) -> ProfileContextFact:
    if not isinstance(fact, ProfileContextFact):
        raise ContractError("expected a ProfileContextFact", "fact")
    if type(fact.schema_version) is not int or fact.schema_version != 1:
        raise ContractError("expected schema version 1", "fact.schema_version")
    if fact.kind != "profile_context":
        raise ContractError("expected profile_context", "fact.kind")
    _identifier(fact.fact_id, "fact.fact_id")
    _identifier(fact.subject_id, "fact.subject_id")
    if fact.context_kind not in ("background", "preference"):
        raise ContractError("expected background or preference", "fact.context_kind")
    _day(fact.recorded_on, "fact.recorded_on")
    for name in ("source", "text"):
        value = getattr(fact, name)
        if not isinstance(value, str) or not value.strip():
            raise ContractError("expected non-empty text", f"fact.{name}")
    return fact


def _fact_from_mapping(raw: object, source: str) -> ProfileContextFact:
    if not isinstance(raw, Mapping):
        raise ContractError("expected a mapping", source)
    names = tuple(field.name for field in fields(ProfileContextFact))
    for name in raw:
        if name not in names:
            raise ContractError("unknown field", f"{source}.{name}")
    for name in names:
        if name not in raw:
            raise ContractError("required field is missing", f"{source}.{name}")
    row = dict(raw)
    day = row["recorded_on"]
    if isinstance(day, str):
        try:
            parsed = date.fromisoformat(day)
            if parsed.isoformat() != day:
                raise ValueError(day)
        except ValueError as exc:
            raise ContractError("expected an ISO date", f"{source}.recorded_on") from exc
        row["recorded_on"] = parsed
    try:
        return _validate_fact(ProfileContextFact(**row))
    except ContractError as exc:
        raise ContractError(exc.message, f"{source}.{exc.path}") from exc
