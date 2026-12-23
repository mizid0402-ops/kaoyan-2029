"""M35 general onboarding and stage diagnostics; see ``contracts/diagnostics.md``.

Public interfaces: session creation, diagnostic input, paper/answer/result submission,
stage-plan confirmation, active-stage lookup, and planning context.
"""

from ky.diagnostics.port import (
    DEFAULT_INITIAL_QUESTION_COUNT,
    DEFAULT_MONTHLY_QUESTION_COUNT,
    Session,
    active_stage_plan,
    build_diagnostic_input,
    create_session,
    diagnostic_context,
    list_sessions,
    record_answers,
    session_view,
    stage_plan_preview,
    submit_paper,
    submit_result,
    submit_stage_plan,
)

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
