"""M62 学习上下文读取；见 ``contracts/learning_context.md``。

公开接口：``planning_learning_context``。
"""

from datetime import date
from typing import Any

from ky.models import ContractError
from ky.workspace import Workspace


def planning_learning_context(workspace: Workspace, as_of: date) -> dict[str, Any] | None:
    """Read optional module evidence; absent registrations preserve legacy inputs."""
    if not isinstance(workspace, Workspace):
        raise ContractError("expected Workspace", "workspace")
    if type(as_of) is not date:
        raise ContractError("expected date", "as_of")
    if workspace.learning_notes is None and workspace.diagnostics is None:
        return None
    result: dict[str, Any] = {"notes": [], "diagnostics": None}
    if workspace.learning_notes is not None:
        from ky.learning_notes import learning_context

        result["notes"] = learning_context(workspace, as_of=as_of)["notes"]
    if workspace.diagnostics is not None:
        from ky.diagnostics import diagnostic_context

        result["diagnostics"] = diagnostic_context(workspace, as_of=as_of)
    return result
