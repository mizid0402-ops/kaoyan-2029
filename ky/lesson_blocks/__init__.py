"""M57 lesson blocks; see contracts/lesson_blocks.md.

Public ports: load_lesson_block_library, resolve_lesson_layouts,
freeze_stage_lesson_layouts, load_stage_lesson_layouts, check_saved_blocks,
fill_blocks, stage_key_parts, task_blocks and task_cards.
"""

from .content import check_saved_blocks, fill_blocks, task_blocks, task_cards
from .library import load_lesson_block_library, resolve_lesson_layouts
from .store import freeze_stage_lesson_layouts, load_stage_lesson_layouts, stage_key_parts

__all__ = [
    "check_saved_blocks", "fill_blocks", "freeze_stage_lesson_layouts",
    "load_lesson_block_library", "load_stage_lesson_layouts", "resolve_lesson_layouts",
    "stage_key_parts", "task_blocks", "task_cards",
]
