"""M35 read models for the local web UI; see ``contracts/diagnostics.md`` section 10.

Public interfaces: ``list_sessions``, ``session_view``, ``stage_plan_preview``.
Reads expose answer keys only after a submitted result and never write state.
"""

from __future__ import annotations

from datetime import date
from typing import Any, Mapping

from ky.diagnostics.common import get_session, parse_date, session_mapping
from ky.diagnostics.result import current_result
from ky.diagnostics.stage_plan import validate_stage_plan
from ky.diagnostics.storage import diagnostics_root, read_mapping, read_session
from ky.models import ContractError
from ky.workspace import Workspace


def _session_summary(session: Mapping[str, Any]) -> dict[str, Any]:
    return {
        **session_mapping(session),
        "exam_task": session["exam_task"],
        "self_study_text": session["self_study_text"],
        "current_result_revision": session["current_result_revision"],
    }


def list_sessions(workspace: Workspace, *, as_of: date | str) -> tuple[Mapping, ...]:
    """List visible sessions, including unfinished work, without creating a store."""
    day = parse_date(as_of, "as_of")
    root = diagnostics_root(workspace)
    if root is None or not root.exists():
        return ()
    sessions = []
    for path in sorted(root.glob("session--dgn-*.yaml")):
        session = read_session(path)
        if parse_date(session["created_on"], "created_on") <= day:
            sessions.append(_session_summary(session))
    sessions.sort(key=lambda row: (row["created_on"], row["session_id"]), reverse=True)
    return tuple(sessions)


def session_view(workspace: Workspace, session_id: str, *, as_of: date | str) -> Mapping:
    """Read one session with safe questions and exact recorded answer strings."""
    day = parse_date(as_of, "as_of")
    root, session = get_session(workspace, session_id)
    if parse_date(session["created_on"], "created_on") > day:
        raise ContractError("diagnostic session is after requested date", "session_id")
    result = current_result(workspace, session)
    if result is not None and parse_date(result["graded_on"], "graded_on") > day:
        result = None
    questions = []
    if session["paper_path"] is not None:
        paper = read_mapping(root / session["paper_path"])
        for question in paper["questions"]:
            visible = dict(question)
            if session["status"] != "result_ready" or result is None:
                for key in ("answer", "explanation", "rubric"):
                    visible.pop(key, None)
            questions.append(visible)
    answers = {}
    if session["answers_path"] is not None:
        captured = read_mapping(root / session["answers_path"])
        answers = dict(captured["answers"])
    plan = _preview_plan(workspace, session, result)
    return {
        "session": _session_summary(session),
        "questions": questions,
        "answers": answers,
        "result": result,
        "stage_plan": plan,
        "stage_plan_confirmed": _plan_confirmed(root, session["session_id"], plan),
    }


def stage_plan_preview(workspace: Workspace, session_id: str) -> Mapping | None:
    """Validate the fixed staged plan without publishing or modifying a session."""
    _, session = get_session(workspace, session_id)
    if session["status"] != "result_ready":
        return None
    return _preview_plan(workspace, session, current_result(workspace, session))


def _preview_plan(workspace: Workspace, session: Mapping[str, Any],
                  result: Mapping[str, Any] | None) -> Mapping | None:
    if session["status"] != "result_ready" or result is None:
        return None
    staging = workspace.write_target("staging")
    path = staging / "diagnostics" / session["session_id"] / "stage_plan.yaml"
    if not path.exists():
        return None
    from ky.diagnostics.common import ensure_staged_path

    staged = ensure_staged_path(path, workspace, "diagnostics", session["session_id"])
    return validate_stage_plan(read_mapping(staged), session, result, workspace)


def _plan_confirmed(root, session_id: str, plan: Mapping | None) -> bool:
    if plan is None:
        return False
    path = root / "active_stage_plans.yaml"
    if not path.exists():
        return False
    history = read_mapping(path).get("history")
    if not isinstance(history, list):
        raise ContractError("invalid active stage plan history", path.as_posix())
    confirmed = [row for row in history if row["session_id"] == session_id]
    if not confirmed:
        return False
    latest = max(confirmed, key=lambda row: row["revision"])
    stored = read_mapping(root / latest["path"])
    stored.pop("stage_plan_revision", None)
    return stored == plan
