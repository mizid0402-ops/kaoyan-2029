"""M50 question levels by review round (``contracts/question_supply.md`` §2).

Public interface: ``LEVELS`` and :func:`target_difficulty`.
"""

from __future__ import annotations

from ky.models import ContractError
from ky.question_bank import DIFFICULTIES

# L1 / L2 / L3, shallow to deep; the names are M31 ``difficulty`` values.
LEVELS = DIFFICULTIES


def target_difficulty(round_number: int) -> str | None:
    """Level for rounds 1-3; ``None`` from round 4 on (single-point past or adapted question)."""
    if type(round_number) is not int or round_number < 1:
        raise ContractError("round_number must be a positive integer", "round_number")
    if round_number <= len(LEVELS):
        return LEVELS[round_number - 1]
    return None
