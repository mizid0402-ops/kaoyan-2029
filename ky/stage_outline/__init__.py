"""M42 dated stage outlines; see contracts/stage_outline.md.

Public ports preserve the baseline, append daily adjustments and days, and supply
generation context. ``stage_outline``, ``outline_scope``, ``outline_baseline_scope`` and
``unconsumed_day`` are the read-only outline views M45 and M53 share.
"""

from .port import (
    check_outline_extension, daily_outline_context, extend_stage_outline, load_stage_outlines,
    revise_outline_day, save_stage_outline,
)
from .view import outline_baseline_scope, outline_scope, stage_outline, unconsumed_day

__all__ = ["check_outline_extension", "daily_outline_context", "extend_stage_outline",
           "load_stage_outlines", "outline_baseline_scope", "outline_scope",
           "revise_outline_day", "save_stage_outline", "stage_outline", "unconsumed_day"]
