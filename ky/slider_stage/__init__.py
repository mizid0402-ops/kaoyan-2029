"""M54 slider stage; see contracts/slider_stage.md.

A slider plan gives each participating subject a list of dateless learning or review
blocks. Public ports:
``split_learning_review``, ``check_slider_plan``, ``effective_block``,
``save_slider_plan``, ``load_slider_plan``, ``next_block``, ``slider_revisions``,
``baseline_outline``, ``backlog``, ``block_of``, ``card_subject_ids``, ``plan_card_subjects``,
``subject_block_kinds``, ``relay_window``, ``stage_blocks_finished`` and ``block_caps``.
A leaf module: it imports only ``ky.models``, ``ky.workspace`` and ``ky.storage``,
never another business module.
"""

from .blocks import (
    card_subject_ids, effective_block, plan_card_subjects, relay_window, stage_blocks_finished,
    subject_block_kinds,
)
from .budget import block_caps
from .constants import (
    BUFFER_RULE, REVIEW_RULE, REVIEW_SHARE, WINDOW_RATIO, default_buffer_days,
    default_parameters, split_learning_review,
)
from .cursor import backlog, next_block
from .plan import check_slider_plan
from .projection import baseline_outline, slider_revisions
from .store import block_of, load_slider_plan, save_slider_plan

__all__ = [
    "BUFFER_RULE", "REVIEW_RULE", "REVIEW_SHARE", "WINDOW_RATIO", "backlog",
    "baseline_outline", "block_caps", "block_of", "card_subject_ids", "check_slider_plan",
    "default_buffer_days", "default_parameters", "effective_block", "load_slider_plan",
    "next_block", "plan_card_subjects", "relay_window", "save_slider_plan", "slider_revisions",
    "split_learning_review", "stage_blocks_finished", "subject_block_kinds",
]
