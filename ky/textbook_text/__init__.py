"""M48 textbook text; see contracts/textbook_text.md.

Locates textbook pages and returns each page's text: the PDF text layer when there is one,
OCR (optional libraries) for scanned pages, cached page by page under ``staging/textbook_text/``.
Public ports: ``read_pages``, ``read_page_ranges``, ``cached_pages``, ``outline_entries``,
``search_pages``, ``seed_ranges``, ``format_pages``, ``pages_cover``. The CLI entry is
``ky.textbook_text.cli``. Only public ports of M0 / M2 / M13 are used.
"""

from .citations import format_pages, pages_cover
from .errors import LockTimeoutError, TextbookTextError
from .locate import outline_entries, search_pages
from .model import (
    OutlineEntry, PageFailure, PageResult, PageText, SeedPlan, SeedRange,
)
from .ocr import OcrEngine, OcrUnavailable, RapidOcrEngine
from .pages import MAX_PAGES_PER_CALL
from .plan import SEED_PAGES_PER_SUBJECT, seed_ranges
from .port import cached_pages, read_page_ranges, read_pages

__all__ = [
    "MAX_PAGES_PER_CALL", "SEED_PAGES_PER_SUBJECT",
    "LockTimeoutError", "OcrEngine", "OcrUnavailable", "OutlineEntry", "PageFailure",
    "PageResult", "PageText", "RapidOcrEngine", "SeedPlan", "SeedRange", "TextbookTextError",
    "cached_pages", "format_pages", "outline_entries", "pages_cover", "read_page_ranges",
    "read_pages", "search_pages", "seed_ranges",
]
