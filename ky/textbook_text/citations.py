"""M48 page formatting and citation check; see contracts/textbook_text.md ("格式化与引用核对").

Public to the package: :func:`format_pages` (the text handed to a model, with a fixed page
header) and :func:`pages_cover` (which cited pages were never actually read).

The header says the number is the PDF page, not the printed page number, because citations in
M36 content use the PDF page order and a model otherwise copies the number printed in the book.
"""

from __future__ import annotations

from typing import Iterable, Mapping, Sequence

from .errors import CODE_BAD_INPUT, TextbookTextError
from .model import PageText

PAGE_HEADER = "=== {resource_id} PDF 第 {page} 页（引用用此页序，不是书内印刷页码）==="


def format_pages(pages: Iterable[PageText]) -> str:
    """One block per page (header line, then the text); blocks are separated by a blank line."""
    blocks = [
        PAGE_HEADER.format(resource_id=page.resource_id, page=page.page) + "\n" + page.text
        for page in pages
    ]
    return "\n\n".join(blocks)


def _page_interval(citation: object, index: int) -> tuple[str, int, int] | None:
    """``(resource_id, start, end)`` of a ``pages`` citation, ``None`` for a ``quote`` one."""
    path = f"citations[{index}]"
    if not isinstance(citation, Mapping) or not isinstance(citation.get("locator"), Mapping):
        raise TextbookTextError("expected {resource_id, locator}", path, CODE_BAD_INPUT)
    locator = citation["locator"]
    if locator.get("type") == "quote":
        return None
    start, end = locator.get("start"), locator.get("end")
    valid = (locator.get("type") == "pages" and isinstance(citation.get("resource_id"), str)
             and all(isinstance(value, int) and not isinstance(value, bool)
                     for value in (start, end)) and 1 <= start <= end)
    if not valid:
        raise TextbookTextError("expected a quote or a valid pages locator", path, CODE_BAD_INPUT)
    return citation["resource_id"], start, end


def pages_cover(
    citations: Sequence[Mapping], done_pages: Mapping[str, set[int]],
) -> tuple[str, ...]:
    """Descriptions of the cited page intervals not wholly inside ``done_pages``.

    ``done_pages`` maps a resource id to the pages whose text the model was given; a ``pages``
    citation of a resource that is not a key counts as having no pages read. ``quote`` citations
    are ignored. An empty result means everything is covered.
    """
    uncovered: dict[str, None] = {}
    for index, citation in enumerate(citations):
        interval = _page_interval(citation, index)
        if interval is None:
            continue
        resource_id, start, end = interval
        # A book that was never read has no pages at all: citing it is not covered.
        done = done_pages.get(resource_id, set())
        if not all(page in done for page in range(start, end + 1)):
            span = str(start) if start == end else f"{start}-{end}"
            uncovered[f"{resource_id} PDF 第 {span} 页"] = None
    return tuple(uncovered)
