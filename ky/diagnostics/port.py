"""M35 public API facade; see ``contracts/diagnostics.md``.

This module assembles the replaceable session, source input, answer/result, stage-plan, and
context components without adding business rules of its own.
"""

from dataclasses import asdict
from typing import Any

from ky.diagnostics.context import diagnostic_context
from ky.diagnostics.input import build_diagnostic_input
from ky.diagnostics.paper import record_answers, submit_paper
from ky.diagnostics.result import submit_result
from ky.diagnostics.session import (
    DEFAULT_INITIAL_QUESTION_COUNT,
    DEFAULT_MONTHLY_QUESTION_COUNT,
    Session,
    create_session,
)
from ky.diagnostics.stage_plan import active_stage_plan, submit_stage_plan
from ky.diagnostics.view import list_sessions, session_view, stage_plan_preview


def public_session(session: dict[str, Any]) -> Session:
    """Adapt one validated stored mapping to the stable immutable session record."""
    from ky.diagnostics.common import session_mapping

    return Session(**session_mapping(session))


__all__ = [
    "DEFAULT_INITIAL_QUESTION_COUNT",
    "DEFAULT_MONTHLY_QUESTION_COUNT",
    "Session",
    "active_stage_plan",
    "build_diagnostic_input",
    "create_session",
    "diagnostic_context",
    "list_sessions",
    "record_answers",
    "session_view",
    "stage_plan_preview",
    "submit_paper",
    "submit_result",
    "submit_stage_plan",
]
