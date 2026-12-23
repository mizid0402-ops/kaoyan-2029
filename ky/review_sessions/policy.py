"""M44 explicit session policy file; contracts/review_sessions.md.

Public ports: default_session_policy, load_session_policy, save_session_policy.
"""

import json
import math

from ky.models import ContractError
from ky.file_io.atomic import replace_bytes
from ky.workspace import Workspace


_DEFAULT = {
    "schema_version": 1, "enabled": True, "recent_strength": 1, "stale_days": 14,
    "lapse_step": 0.3, "lapse_cap": 3, "incorrect_factor": 1.5,
    "group_base_minutes": 3, "group_load_minutes": 3,
    "word_load_divisor": 4, "cards_per_minute": 3,
}


def default_session_policy():
    """Return an editable initial estimate policy, not an implicit activation."""
    return dict(_DEFAULT)


def _validate(value):
    if not isinstance(value, dict) or set(value) != set(_DEFAULT):
        raise ContractError("invalid session policy fields", "review_session_policy")
    if type(value["schema_version"]) is not int or value["schema_version"] != 1:
        raise ContractError("expected schema 1", "review_session_policy.schema_version")
    if type(value["enabled"]) is not bool:
        raise ContractError("expected boolean", "review_session_policy.enabled")
    for key in set(_DEFAULT) - {"schema_version", "enabled"}:
        number = value[key]
        if (isinstance(number, bool) or not isinstance(number, (int, float))
                or not math.isfinite(number) or number < 0):
            raise ContractError("expected finite nonnegative value", f"review_session_policy.{key}")
    for key in ("stale_days", "word_load_divisor", "cards_per_minute"):
        if value[key] <= 0:
            raise ContractError("expected positive value", f"review_session_policy.{key}")
    for key in ("lapse_cap", "cards_per_minute"):
        if type(value[key]) is not int:
            raise ContractError("expected integer", f"review_session_policy.{key}")
    return dict(value)


def _policy_path(workspace):
    if not isinstance(workspace, Workspace):
        raise ContractError("expected Workspace", "workspace")
    return workspace.write_target("state.plans") / "review_session_policy.json"


def load_session_policy(workspace):
    """Absent policy preserves the legacy path; an invalid existing policy fails closed."""
    path = _policy_path(workspace)
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except (OSError, UnicodeError) as exc:
        raise ContractError("cannot read session policy", path.as_posix()) from exc
    try:
        return _validate(json.loads(raw))
    except (ValueError, UnicodeError) as exc:
        raise ContractError("invalid session policy JSON", path.as_posix()) from exc


def save_session_policy(workspace, policy):
    """Explicitly adopt a validated policy; no GET or model call invokes this port."""
    path = _policy_path(workspace)
    value = _validate(policy)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        raw = (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        replace_bytes(path, raw)
    except OSError as exc:
        raise ContractError("cannot save session policy", path.as_posix()) from exc
    return value
