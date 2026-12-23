"""M35 diagnostic sessions (``contracts/diagnostics.md`` sections 2–3).

Public interfaces: :class:`Session` and :func:`create_session`.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any

from ky.diagnostics.common import get_session, integer, parse_date, session_mapping, text
from ky.diagnostics.storage import diagnostics_root, session_path, write_session
from ky.models import ContractError, load_config
from ky.workspace import Workspace

DEFAULT_INITIAL_QUESTION_COUNT = 20
DEFAULT_MONTHLY_QUESTION_COUNT = 10


def _selected_subjects(workspace: Workspace, subjects: Sequence[str] | None) -> tuple[str, ...]:
    config = load_config(workspace.require("settings.exam_config"))
    active = tuple(subject.subject_id for subject in config.active_subjects())
    textbook_only = {
        subject for subject, profile in workspace.subject_profiles.items()
        if profile.question_source == "textbook_only"
    }
    if subjects is None:
        selected = tuple(subject for subject in active if subject not in textbook_only)
        if not selected:
            raise ContractError("no subject has past questions for diagnostics", "subjects")
        return selected

    configured = set(active)
    if not isinstance(subjects, Sequence) or isinstance(subjects, (str, bytes)):
        raise ContractError("subjects must be a sequence of subject ids", "subjects")
    if any(not isinstance(subject, str) or not subject for subject in subjects):
        raise ContractError("subjects must contain non-empty ids", "subjects")
    selected = tuple(subjects)
    if not selected or len(set(selected)) != len(selected):
        raise ContractError("subjects must be a non-empty unique sequence", "subjects")
    for subject in selected:
        if subject not in configured:
            raise ContractError("subject is not an active exam subject", f"subjects.{subject}")
        if subject in textbook_only:
            raise ContractError(
                "textbook_only subject has no past questions for diagnostics", f"subjects.{subject}"
            )
    return selected


@dataclass(frozen=True)
class Session:
    session_id: str
    kind: str
    question_count: int
    status: str
    created_on: str
    target_date: str
    phase_start: str
    phase_end: str
    available_minutes: int
    subjects: tuple[str, ...]
    previous_session_id: str | None
    input_path: str | None
    paper_path: str | None
    result_path: str | None


def create_session(
    workspace: Workspace,
    *,
    kind: str,
    exam_task: str,
    target_date: date | str,
    phase_start: date | str,
    phase_end: date | str,
    available_minutes: int,
    self_study_text: str,
    created_on: date | str,
    subjects: Sequence[str] | None = None,
    question_count: int | None = None,
    previous_session_id: str | None = None,
) -> Session:
    """Create a local session using configured subjects and caller-supplied dates."""
    if kind not in ("initial", "monthly"):
        raise ContractError("expected initial or monthly", "kind")
    task = text(exam_task, "exam_task")
    notes = text(self_study_text, "self_study_text", allow_empty=True)
    created = parse_date(created_on, "created_on")
    target = parse_date(target_date, "target_date")
    start = parse_date(phase_start, "phase_start")
    end = parse_date(phase_end, "phase_end")
    minutes = integer(available_minutes, "available_minutes")
    count = question_count
    if count is None:
        count = (DEFAULT_INITIAL_QUESTION_COUNT if kind == "initial"
                 else DEFAULT_MONTHLY_QUESTION_COUNT)
    count = integer(count, "question_count", minimum=1)
    if not created < target or not created <= start < end <= target:
        raise ContractError("phase dates must be ordered before target date", "phase_end")
    if not isinstance(workspace, Workspace):
        raise ContractError("expected Workspace", "workspace")
    selected = _selected_subjects(workspace, subjects)
    prior_id = previous_session_id
    if prior_id is not None:
        if kind != "monthly":
            raise ContractError("only monthly sessions can link a prior session",
                                "previous_session_id")
        prior = get_session(workspace, prior_id)[1]
        prior_id = prior["session_id"]
        if prior["status"] != "result_ready":
            raise ContractError("previous session must have a submitted result",
                                "previous_session_id")
    root = diagnostics_root(workspace, writing=True)
    session_id = f"dgn-{uuid.uuid4().hex}"
    raw: dict[str, Any] = {
        "schema_version": 1, "session_id": session_id, "kind": kind,
        "question_count": count, "status": "created", "created_on": created.isoformat(),
        "exam_task": task, "target_date": target.isoformat(),
        "phase_start": start.isoformat(), "phase_end": end.isoformat(),
        "available_minutes": minutes, "self_study_text": notes,
        "subjects": list(selected), "previous_session_id": prior_id,
        "result_revisions": [], "input_path": None, "input_hash": None,
        "paper_path": None, "answers_path": None, "recorded_on": None,
        "result_path": None, "current_result_revision": None,
    }
    write_session(session_path(root, session_id), raw)
    return Session(**session_mapping(raw))
