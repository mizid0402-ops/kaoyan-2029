"""M54 shared validators; see contracts/slider_stage.md.

Small, side-effect-free checks used by every module of the package. Each rejection raises
``ContractError`` with the offending field path (AGENTS.md known defect 6), so a bad
argument never turns into a ``TypeError`` further down.
"""

from __future__ import annotations

import re
from datetime import date
from typing import Any, Mapping

from ky.models import ContractError

# Same pattern as the M37 stage key (ky/initial_stage/continuation.py KEY_PATTERN); M54 may
# not import M37, so the key is split here only to name the plan file (spec 2.4).
STAGE_KEY_PATTERN = re.compile(
    r"self_report/([0-9a-f]{32})/([1-9][0-9]*)/(0|[1-9][0-9]*)"
)


def require_int(value: object, path: str, *, minimum: int) -> int:
    """An integer (never a bool) that is at least ``minimum``."""
    if type(value) is not int or value < minimum:
        raise ContractError(f"expected an integer >= {minimum}", path)
    return value


def require_text(value: object, path: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ContractError("expected non-empty text", path)
    return value


def require_iso_day(value: object, path: str) -> date:
    """A canonical ISO date string (``2027-01-04``), returned as a ``date``."""
    if not isinstance(value, str):
        raise ContractError("expected ISO date", path)
    try:
        parsed = date.fromisoformat(value)
    except ValueError as exc:
        raise ContractError("expected ISO date", path) from exc
    if parsed.isoformat() != value:
        raise ContractError("expected ISO date", path)
    return parsed


def require_fields(value: object, fields: set[str], path: str) -> Mapping[str, Any]:
    """A mapping whose keys are exactly ``fields``."""
    if not isinstance(value, Mapping) or set(value) != fields:
        raise ContractError(f"expected exactly the fields {sorted(fields)}", path)
    return value


def stage_key_parts(value: object, path: str) -> tuple[str, str, str]:
    """Split a stage key into ``(plan_id, revision, phase_index)``."""
    if not isinstance(value, str) or STAGE_KEY_PATTERN.fullmatch(value) is None:
        raise ContractError("expected a self_report stage key", path)
    plan_id, revision, index = STAGE_KEY_PATTERN.fullmatch(value).groups()
    return plan_id, revision, index
