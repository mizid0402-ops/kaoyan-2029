"""M50 question supply (``docs/模块地图.md`` M50; spec ``contracts/question_supply.md``).

A1 part: review rounds and the round-to-level mapping.
A2 part: which review items lack a question they can be given (M47's question step fills them).
Public interfaces: :func:`review_round`, :func:`item_round`, ``LEVELS``,
:func:`target_difficulty`, :class:`LevelGap`, :class:`GapReport` and :func:`missing_level_gaps`.
"""

from .gaps import GapReport, LevelGap, missing_level_gaps
from .levels import LEVELS, target_difficulty
from .rounds import item_round, review_round

__all__ = [
    "GapReport", "LEVELS", "LevelGap", "item_round", "missing_level_gaps", "review_round",
    "target_difficulty",
]
