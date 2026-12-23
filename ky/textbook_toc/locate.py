"""M49 contents-page location; see contracts/textbook_toc.md ("找目录页").

Either the caller names the contents pages, or the front of the book is scanned page by page
until the contents run ends. Scanning page by page (not one big read) stops as soon as the
contents are over, so a scanned book never has more pages recognised than it needs; pages
already recognised are cached by M48 and are not recognised again on a rerun.
"""

from __future__ import annotations

from dataclasses import dataclass

from .checks import TOC_PAGES_MAX
from .model import STATUS_INCOMPLETE, STATUS_NO_TOC
from .parse import TOC_MIN_ENTRIES_PER_PAGE, is_marker_line, parse_toc
from .source import PageFetcher

# Front matter (cover, copyright, preface, contents) of a textbook is far shorter than this;
# scanning further would only recognise body pages that cannot be contents.
AUTO_SCAN_PAGES = 24

# Two pages in a row that do not look like contents end the run (one short page may sit
# between contents pages, e.g. a page of figures).
_MISSES_TO_END = 2


@dataclass(frozen=True)
class TocPages:
    """The contents pages and their text (one item per page; ``""`` for an unreadable page).

    ``unreadable`` lists the pages M48 could not read at all (the build must not call the index
    complete then). When the pages were scanned for, it also covers the pages the scan looked at
    after the first contents page, the ones that decided where the contents end included: an
    unreadable page there may be a contents page that was cut off.
    """

    first: int
    last: int
    texts: tuple[str, ...]
    unreadable: tuple[int, ...] = ()


@dataclass(frozen=True)
class Located:
    """``pages`` is set when found; otherwise ``status`` is ``no_toc`` or ``incomplete``."""

    pages: TocPages | None
    status: str | None
    notes: tuple[str, ...] = ()


def looks_like_toc(text: str) -> bool:
    """A marker line, or enough parsed entries on this page alone."""
    return (any(is_marker_line(line) for line in text.splitlines())
            or len(parse_toc([text]).entries) >= TOC_MIN_ENTRIES_PER_PAGE)


def read_given_pages(fetcher: PageFetcher, first: int, last: int) -> Located:
    fetched = fetcher.fetch(first, last)
    if fetched.missing:
        return Located(None, STATUS_INCOMPLETE, (f"toc_pages_missing:{fetched.missing[0]}",))
    texts = tuple(fetched.texts.get(page, "") for page in range(first, last + 1))
    return Located(TocPages(first, last, texts, fetched.unreadable), None)


def find_toc_pages(fetcher: PageFetcher, page_count: int) -> Located:
    """Scan pages ``1..AUTO_SCAN_PAGES`` for the contents run."""
    scan_last = min(AUTO_SCAN_PAGES, page_count)
    first: int | None = None
    texts: list[str] = []
    unreadable: list[int] = []
    misses = 0
    for page in range(1, scan_last + 1):
        fetched = fetcher.fetch(page, page)
        if fetched.missing:
            return Located(None, STATUS_INCOMPLETE, (f"scan_stopped_at_page:{page}",))
        if first is not None:
            unreadable.extend(fetched.unreadable)
        text = fetched.texts.get(page, "")
        looks = looks_like_toc(text)
        if first is None:
            if looks:
                first, texts = page, [text]
            continue
        texts.append(text)
        misses = 0 if looks else misses + 1
        if misses == _MISSES_TO_END or len(texts) - misses >= TOC_PAGES_MAX:
            break
    if first is None:
        return Located(None, STATUS_NO_TOC, (f"scanned_pages:1-{scan_last}",))
    kept = texts[:len(texts) - misses]
    return Located(
        TocPages(first, first + len(kept) - 1, tuple(kept), tuple(unreadable)), None)
