"""M35 context assembly for route and study planners; see ``contracts/diagnostics.md``.

Exports ``diagnostic_context`` for date-scoped diagnostic and plan reads.
"""

from __future__ import annotations

from datetime import date
from typing import Any, Mapping

from ky.diagnostics.common import parse_date, session_id as validate_session_id
from ky.diagnostics.result import current_result
from ky.diagnostics.stage_plan import active_stage_plan
from ky.diagnostics.storage import diagnostics_root, read_session
from ky.models import ContractError
from ky.workspace import Workspace


def _completed_sessions(workspace: Workspace, root, as_of: date) -> list[tuple[dict, dict]]:
    sessions = []
    for path in sorted(root.glob("session--dgn-*.yaml")):
        session = read_session(path)
        if (session.get("status") == "result_ready"
                and parse_date(session["created_on"], "created_on") <= as_of):
            result = current_result(workspace, session)
            if result is not None and parse_date(result["graded_on"], "graded_on") <= as_of:
                sessions.append((session, result))
    sessions.sort(key=lambda pair: (pair[0]["created_on"], pair[0]["session_id"]),
                  reverse=True)
    return sessions


def _summaries(sessions: list[tuple[dict, dict]]) -> list[dict[str, Any]]:
    summaries = []
    for session, result in sessions:
        summaries.append({
            "session_id": session["session_id"],
            "created_on": session["created_on"],
            "revision": session["current_result_revision"],
            "knowledge_findings": result["knowledge_findings"],
        })
    return summaries


def diagnostic_context(
    workspace: Workspace,
    session_id: str | None = None,
    *,
    as_of: date | str,
) -> dict[str, Any] | None:
    """Return the requested or latest completed assessment with active plan."""
    day = parse_date(as_of, "as_of")
    root = diagnostics_root(workspace)
    if root is None or not root.exists():
        return None
    completed = _completed_sessions(workspace, root, day)
    if session_id is not None:
        selected_id = validate_session_id(session_id)
        matching = [pair for pair in completed if pair[0]["session_id"] == selected_id]
        if not matching:
            raise ContractError("completed diagnostic session not found", "session_id")
        selected_pair = matching[0]
    elif completed:
        selected_pair = completed[0]
    else:
        return None
    selected, result = selected_pair
    result["revision"] = selected["current_result_revision"]
    plan = active_stage_plan(workspace, as_of=day)
    history = [pair for pair in completed if pair[0]["session_id"] != selected["session_id"]]
    return _context_mapping(workspace, selected, result, plan, history)


def _context_mapping(workspace: Workspace, session: Mapping[str, Any],
                     result: Mapping[str, Any], plan: Mapping[str, Any] | None,
                     completed: list[tuple[dict, dict]]) -> dict[str, Any]:
    return {
        "session_id": session["session_id"],
        "self_study_text": session["self_study_text"],
        "diagnostic_response": (plan or {}).get("diagnostic_response"),
        "exam_task": session["exam_task"], "target_date": session["target_date"],
        "phase": {"start": session["phase_start"], "end": session["phase_end"],
                  "available_minutes": session["available_minutes"]},
        "subjects": list(session["subjects"]),
        "subject_features": {
            subject: list(workspace.subject_profiles[subject].features)
            for subject in session["subjects"]
        },
        "result": dict(result),
        "historical_summaries": _summaries(completed),
        "active_stage_plan": dict(plan) if plan is not None else None,
    }
