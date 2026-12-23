"""M36 validation helpers; see contracts/daily_learning_content.md.

Module-internal helpers: object_fields, text, integer, check_day and child_path.
"""

from datetime import date
from pathlib import Path
from typing import Any

from ky.models import ContractError
from ky.workspace import Workspace


def check_day(workspace: object, day: object) -> None:
    if not isinstance(workspace, Workspace):
        raise ContractError("expected Workspace", "workspace")
    if type(day) is not date:
        raise ContractError("expected date", "day")


def object_fields(value: object, keys: set[str], path: str) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) != keys:
        raise ContractError("invalid object fields", path)
    return value


def text(value: object, path: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ContractError("expected non-empty text", path)
    return value


def integer(value: object, path: str, minimum: int = 1) -> int:
    if type(value) is not int or value < minimum:
        raise ContractError(f"expected integer >= {minimum}", path)
    return value


def child_path(root: Path, name: str) -> Path:
    path = root / name
    try:
        path.resolve().relative_to(root.resolve())
    except (ValueError, OSError, RuntimeError) as exc:
        raise ContractError("path escapes registered directory", path.as_posix()) from exc
    return path
