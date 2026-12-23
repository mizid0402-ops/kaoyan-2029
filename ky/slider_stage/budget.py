"""M54 per-block minute caps; see contracts/slider_stage.md (3.3 freeze fallback).

A block's nominal minutes may not exceed the subject's new-content budget on the day the
block lands without sliding (``start + seq``). A zero budget that day (freeze, no free
time) does not mean the block is worth zero minutes, so that day takes the median of the
subject's non-zero budgets instead (spec 3.3) and the swap is recorded.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any, Mapping, Sequence

from ky.models import ContractError


def block_caps(
    start: date,
    daily_minutes: Sequence[Mapping[str, Any]],
    subject_id: str,
) -> tuple[list[int], list[dict[str, Any]]]:
    """Return ``(caps, substituted)`` for one subject.

    ``caps[i]`` is the ceiling for block ``seq = i``; ``substituted`` lists the days whose
    zero budget was replaced, as ``{date, subject_id, from, to}``.
    """
    budgets = [day["new_minutes_by_subject"][subject_id] for day in daily_minutes]
    nonzero = sorted(value for value in budgets if value > 0)
    if not nonzero:
        raise ContractError("subject has no new-content budget in the plan window",
                            f"daily_minutes.new_minutes_by_subject.{subject_id}")
    # The smaller middle value when the count is even (Q11).
    median = nonzero[(len(nonzero) - 1) // 2]
    caps = []
    substituted = []
    for offset, budget in enumerate(budgets):
        if budget > 0:
            caps.append(budget)
            continue
        caps.append(median)
        substituted.append({"date": (start + timedelta(days=offset)).isoformat(),
                            "subject_id": subject_id, "from": 0, "to": median})
    return caps, substituted
