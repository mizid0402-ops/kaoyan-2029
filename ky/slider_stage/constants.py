"""M54 spec constants and the learning / review split; see contracts/slider_stage.md.

The constants are not in the exam config (R-M9). Every plan records the values it was made
with in ``parameters``, and later checks recompute with the recorded values, so changing a
constant here never alters a saved plan.
"""

from __future__ import annotations

import math
from fractions import Fraction
from typing import Any, Mapping, Sequence

from ky.models import ContractError

from .common import require_fields, require_int

__all__ = ["BUFFER_RULE", "REVIEW_RULE", "REVIEW_SHARE", "WINDOW_RATIO",
           "default_buffer_days", "default_parameters", "split_learning_review"]

BUFFER_RULE = "ceil_half"
REVIEW_RULE = "base_share"
REVIEW_SHARE = (8, 30)
# U3: window = 1.5 x planned days. ``ceil_half`` is the rounding rule for that ratio.
WINDOW_RATIO = Fraction(3, 2)
_PARAMETER_FIELDS = {"buffer_rule", "review_rule", "review_share"}
_V3_REVIEW_NUMERATORS = (5, 8, 10, 15)


def default_parameters() -> dict[str, Any]:
    """The values a new plan records in its ``parameters`` field."""
    return {"buffer_rule": BUFFER_RULE, "review_rule": REVIEW_RULE,
            "review_share": list(REVIEW_SHARE)}


def default_buffer_days(planned_days: int) -> int:
    """Buffer length U3 gives a plan of ``planned_days`` (``ceil(N / 2)``)."""
    require_int(planned_days, "planned_days", minimum=1)
    return math.ceil(Fraction(planned_days) * (WINDOW_RATIO - 1))


def review_share(parameters: object) -> Fraction:
    """Validate a plan's ``parameters`` and return its review share as a ``Fraction``."""
    if not isinstance(parameters, Mapping) or set(parameters) != _PARAMETER_FIELDS:
        raise ContractError(f"expected exactly the fields {sorted(_PARAMETER_FIELDS)}",
                            "parameters")
    if parameters["buffer_rule"] != BUFFER_RULE:
        raise ContractError(f"unknown buffer rule (known: {BUFFER_RULE})",
                            "parameters.buffer_rule")
    if parameters["review_rule"] != REVIEW_RULE:
        raise ContractError(f"unknown review rule (known: {REVIEW_RULE})",
                            "parameters.review_rule")
    share = parameters["review_share"]
    if not isinstance(share, (list, tuple)) or len(share) != 2:
        raise ContractError("expected [numerator, denominator]", "parameters.review_share")
    numerator = require_int(share[0], "parameters.review_share[0]", minimum=1)
    denominator = require_int(share[1], "parameters.review_share[1]", minimum=numerator)
    return Fraction(numerator, denominator)


def check_v3_parameters(parameters: object) -> None:
    """Stage intent sections 2 and 3.2 freeze the window rule and exact share tier."""
    fields = require_fields(parameters, _PARAMETER_FIELDS, "parameters")
    if fields["buffer_rule"] not in (BUFFER_RULE, "hard_fit"):
        raise ContractError("unknown buffer rule (known: ceil_half, hard_fit)",
                            "parameters.buffer_rule")
    if fields["review_rule"] != REVIEW_RULE:
        raise ContractError(f"unknown review rule (known: {REVIEW_RULE})",
                            "parameters.review_rule")
    share = fields["review_share"]
    if (not isinstance(share, list) or len(share) != 2
            or any(type(value) is not int for value in share)
            or share[0] not in _V3_REVIEW_NUMERATORS or share[1] != 30):
        raise ContractError("expected one of [5, 30], [8, 30], [10, 30], [15, 30]",
                            "parameters.review_share")


def _minute_rows(daily_minutes: object) -> list[tuple[int, int]]:
    if not isinstance(daily_minutes, Sequence) or isinstance(daily_minutes, (str, bytes)):
        raise ContractError("expected a list of days", "daily_minutes")
    rows = []
    for index, day in enumerate(daily_minutes):
        prefix = f"daily_minutes[{index}]"
        if not isinstance(day, Mapping):
            raise ContractError("expected a day object", prefix)
        total = require_int(day.get("total_minutes"), f"{prefix}.total_minutes", minimum=0)
        base = require_int(day.get("base_minutes"), f"{prefix}.base_minutes", minimum=0)
        rows.append((total, base))
    return rows


def split_learning_review(
    daily_minutes: Sequence[Mapping[str, Any]],
    parameters: Mapping[str, Any],
) -> tuple[int, int]:
    """Return ``(L, R)`` for the planned days (rule B, spec 3.1).

    Review needs ``share x sum(base_minutes)`` minutes; R is the smallest tail of days whose
    ``total_minutes`` cover it. Exact ``Fraction`` arithmetic, no clock, no file access.
    """
    if isinstance(parameters, Mapping) and parameters.get("buffer_rule") == "hard_fit":
        rows = _minute_rows(daily_minutes)
        check_v3_parameters(parameters)
        return _split(rows, Fraction(*parameters["review_share"]))
    return split_legacy_learning_review(daily_minutes, parameters)


def split_legacy_learning_review(
    daily_minutes: Sequence[Mapping[str, Any]],
    parameters: Mapping[str, Any],
) -> tuple[int, int]:
    """Recompute a v1/v2 plan without accepting the v3-only buffer rule."""
    rows = _minute_rows(daily_minutes)
    share = review_share(parameters)
    return _split(rows, share)


def _split(rows: Sequence[tuple[int, int]], share: Fraction) -> tuple[int, int]:
    need = share * sum(base for _total, base in rows)
    covered = 0
    for review_days in range(1, len(rows) + 1):
        covered += rows[-review_days][0]
        if covered >= need:
            break
    else:
        raise ContractError("stage too short for its review share", "daily_minutes")
    learning_days = len(rows) - review_days
    if learning_days < 1:
        raise ContractError("stage too short for its review share", "daily_minutes")
    return learning_days, review_days
