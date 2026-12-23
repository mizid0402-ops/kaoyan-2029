"""M35 internal validation helpers; see ``contracts/diagnostics.md``.

Provides date, text, session, and staging-path validation used by the public port.
"""

from __future__ import annotations

from datetime import date, datetime
from pathlib import Path
from typing import Any, Mapping

from ky.diagnostics.storage import diagnostics_root, read_session, session_path
from ky.models import ContractError
from ky.workspace import Workspace


def parse_date(value: object, field: str) -> date:
    if isinstance(value, datetime):
        raise ContractError("datetime is not a date", field)
    if type(value) is date:
        return value
    if not isinstance(value, str):
        raise ContractError("expected YYYY-MM-DD", field)
    try:
        parsed = date.fromisoformat(value)
    except ValueError as exc:
        raise ContractError("expected YYYY-MM-DD", field) from exc
    if parsed.isoformat() != value:
        raise ContractError("expected YYYY-MM-DD", field)
    return parsed


def integer(value: object, field: str, *, minimum: int = 0) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise ContractError(f"expected integer >= {minimum}", field)
    return value


def text(value: object, field: str, *, allow_empty: bool = False) -> str:
    if not isinstance(value, str) or (not allow_empty and not value.strip()):
        raise ContractError("expected text", field)
    return value


def session_id(value: object) -> str:
    import re

    if not isinstance(value, str) or not re.fullmatch(r"dgn-[0-9a-f]{32}", value):
        raise ContractError("invalid diagnostic session id", "session_id")
    return value


def get_session(workspace: Workspace, value: object) -> tuple[Path, dict[str, Any]]:
    sid = session_id(value)
    root = diagnostics_root(workspace)
    if root is None:
        raise ContractError("state.diagnostics is not registered", "state.diagnostics")
    path = session_path(root, sid)
    if not path.is_file():
        raise ContractError("diagnostic session not found", path.as_posix())
    return root, read_session(path)


def ensure_staged_path(path_value: str | Path, workspace: Workspace, category: str,
                       session: str) -> Path:
    if not isinstance(path_value, (str, Path)):
        raise ContractError("expected a staged path", "staged_path")
    path = Path(path_value)
    staging = workspace.write_target("staging")
    category_root = staging / category
    session_root = category_root / session
    try:
        resolved_staging = staging.resolve(strict=False)
        resolved_category = category_root.resolve(strict=False)
        resolved_session = session_root.resolve(strict=False)
        resolved_path = path.resolve(strict=True)
        resolved_category.relative_to(resolved_staging)
        resolved_session.relative_to(resolved_category)
        resolved_path.relative_to(resolved_session)
    except (OSError, RuntimeError, ValueError) as exc:
        raise ContractError("staged file must resolve under the session staging folder",
                            path.as_posix()) from exc
    if not resolved_path.is_file():
        raise ContractError("staged artifact must be a file", path.as_posix())
    return resolved_path


def session_mapping(raw: Mapping[str, Any]) -> dict[str, Any]:
    """Return stable fields without exposing mutable storage mappings."""
    return {
        "session_id": raw["session_id"], "kind": raw["kind"],
        "question_count": raw["question_count"], "status": raw["status"],
        "created_on": raw["created_on"], "target_date": raw["target_date"],
        "phase_start": raw["phase_start"], "phase_end": raw["phase_end"],
        "available_minutes": raw["available_minutes"], "subjects": tuple(raw["subjects"]),
        "previous_session_id": raw.get("previous_session_id"),
        "input_path": raw.get("input_path"), "paper_path": raw.get("paper_path"),
        "result_path": raw.get("result_path"),
    }
