"""M48 textbook-text public port; see contracts/textbook_text.md.

Module M48 (``docs/模块地图.md``). Public functions:

* :func:`read_pages` / :func:`read_page_ranges` - page text, text layer first, OCR for scanned
  pages, cached page by page under ``staging/textbook_text/`` (resumable);
* :func:`cached_pages` - only what is already cached, never recognises;
* ``locate.outline_entries`` / ``locate.search_pages`` - find pages without any OCR;
* ``plan.seed_ranges`` - seed page intervals from an M36 input package;
* ``citations.format_pages`` / ``citations.pages_cover`` - hand text to a model and check
  that every cited page was actually read.

Only public ports of M0 (workspace), M2 (ledger) and M13 (atomic write) are used.
"""

from __future__ import annotations

import time

from ky.workspace import Workspace

from .model import PageResult
from .ocr import OcrEngine, PageRenderer
from .reader import Clock, cached_pages, read_page_ranges

__all__ = ["cached_pages", "read_page_ranges", "read_pages"]


def read_pages(
    workspace: Workspace, resource_id: str, first: int, last: int, *,
    engine: OcrEngine | None = None, renderer: PageRenderer | None = None,
    max_seconds: float | None = None, refresh: bool = False, clock: Clock = time.monotonic,
) -> PageResult:
    """Read PDF pages ``first..last`` (1-based, inclusive) of one ledger resource.

    ``engine`` / ``renderer`` replace the default RapidOCR engine and pypdfium2 renderer;
    ``clock`` replaces ``time.monotonic`` (tests inject all three).
    """
    return read_page_ranges(
        workspace, resource_id, [(first, last)], engine=engine, renderer=renderer,
        max_seconds=max_seconds, refresh=refresh, clock=clock,
    )
