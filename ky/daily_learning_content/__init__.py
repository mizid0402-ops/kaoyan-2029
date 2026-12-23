"""M36 daily teaching-content ports; see contracts/daily_learning_content.md.

SW-LC01 portable core lives in core/. Hosts own registration and teaching
sources. Public interfaces are listed in __all__ and reference.module_catalog.
"""

from .input import build_daily_input, daily_input_data
from .learning_view import load_learning_view
from .port import proposal_tasks, read_daily_submission, submit_daily_content
from .preview import build_daily_preview_input, load_daily_preview, save_daily_preview
from .revision import build_daily_revision_input, submit_daily_revision
from .storage import (
    latest_content_date, lesson_titles, lesson_titles_from_history, load_content_history,
    load_daily_content,
)
from .sources import teaching_source_snapshot
from .validation import validate_teaching_citations

__all__ = ["build_daily_input", "daily_input_data", "submit_daily_content",
           "read_daily_submission", "proposal_tasks", "load_daily_content", "load_content_history",
           "latest_content_date", "lesson_titles", "lesson_titles_from_history",
           "build_daily_preview_input",
           "save_daily_preview", "load_daily_preview", "load_learning_view"]
__all__ += ["teaching_source_snapshot", "validate_teaching_citations"]
__all__ += ["build_daily_revision_input", "submit_daily_revision"]
