"""M48 page location without OCR; see contracts/textbook_text.md ("定位教材页").

Public to the package: :func:`outline_entries`, :func:`search_pages`, :func:`normalize_for_search`.
Both functions are read-only (no cache is written) and treat "cannot locate" as a normal
answer: an empty result, never an error. A scanned book without a usable outline simply cannot
be located here; the caller falls back to seed pages.
"""

from __future__ import annotations

import re
from typing import Iterator, Sequence

from pypdf.errors import PyPdfError

from ky.workspace import Workspace

from . import extract
from .errors import CODE_BAD_ARGUMENT, TextbookTextError
from .model import METHOD_TEXT_LAYER, OutlineEntry
from .pages import Resource, check_resource_id, resolve_resource

# An outline whose titles are mostly page numbers (typical of scanned books) is not a table of
# contents. Below this share of usable bookmarks the whole outline is treated as absent, since
# a few real titles among hundreds of numbers would mislead the page-choosing model.
OUTLINE_USABLE_RATIO = 0.5

_PAGE_LABEL_RE = re.compile(r"(?:\d+|(?:page|p\.?)\s*\d+|第\s*\d+\s*页)", re.IGNORECASE)
_CJK_GAP_RE = re.compile("(?<=[㐀-鿿])\\s+(?=[㐀-鿿])")


def normalize_for_search(text: str) -> str:
    """Drop newlines and blanks between two Chinese characters.

    PDF text layers break lines inside Chinese words, so a phrase would otherwise miss; the
    phrase is normalised the same way before matching.
    """
    return _CJK_GAP_RE.sub("", text)


def _bookmarks(items: list, depth: int) -> Iterator[tuple[object, int]]:
    """Yield ``(destination, depth)``; pypdf nests a bookmark's children as a following list."""
    for item in items:
        if isinstance(item, list):
            yield from _bookmarks(item, depth + 1)
        else:
            yield item, depth


def _is_page_label(title: str) -> bool:
    return _PAGE_LABEL_RE.fullmatch(title.strip()) is not None


def _usable_entries(resource: Resource) -> tuple[int, list[OutlineEntry]]:
    """``(all bookmarks, those that are real titles pointing into the PDF)``."""
    reader = resource.reader
    try:
        top_level = list(reader.outline)
    except PyPdfError:
        return 0, []  # an outline that cannot be parsed is as good as none
    total = 0
    usable: list[OutlineEntry] = []
    for destination, depth in _bookmarks(top_level, 0):
        total += 1
        title = str(getattr(destination, "title", "") or "").strip()
        # ``get_destination_page_number`` is 0-based (or None when it points nowhere).
        zero_based = reader.get_destination_page_number(destination)
        if zero_based is None or not title or _is_page_label(title):
            continue
        page = zero_based + 1
        if 1 <= page <= resource.page_count:
            usable.append(OutlineEntry(title=title, page=page, depth=depth))
    return total, usable


def outline_entries(workspace: Workspace, resource_id: str) -> tuple[OutlineEntry, ...]:
    """Real table-of-contents bookmarks of a PDF; empty when it has none worth using."""
    check_resource_id(resource_id)
    resource = resolve_resource(workspace, resource_id)
    total, usable = _usable_entries(resource)
    if total == 0 or len(usable) < total * OUTLINE_USABLE_RATIO:
        return ()
    return tuple(usable)


def _check_search_arguments(
    phrases: object, limit: object, resource_id: str,
) -> tuple[str, ...]:
    if not isinstance(phrases, (list, tuple)) or not phrases:
        raise TextbookTextError(
            "phrases must be a non-empty list of text", resource_id, CODE_BAD_ARGUMENT,
        )
    for phrase in phrases:
        if not isinstance(phrase, str) or not normalize_for_search(phrase).strip():
            raise TextbookTextError(
                "every phrase must be non-blank text", resource_id, CODE_BAD_ARGUMENT,
            )
    if not isinstance(limit, int) or isinstance(limit, bool) or limit < 1:
        raise TextbookTextError(
            "limit must be a positive integer", resource_id, CODE_BAD_ARGUMENT,
        )
    return tuple(phrases)


def _scan_pages(resource: Resource, needles: dict[str, str], limit: int) -> dict[str, list[int]]:
    hits: dict[str, list[int]] = {phrase: [] for phrase in needles}
    for page in range(1, resource.page_count + 1):
        if all(len(pages) >= limit for pages in hits.values()):
            break
        try:
            inspection = extract.inspect_page(resource.reader, page)
        except Exception:  # an unreadable page is treated like a scanned one: not searchable
            continue
        if inspection.method != METHOD_TEXT_LAYER:
            continue  # scanned pages take no part: searching them would need OCR
        text = normalize_for_search(inspection.text)
        for phrase, needle in needles.items():
            if len(hits[phrase]) < limit and needle in text:
                hits[phrase].append(page)
    return hits


def search_pages(
    workspace: Workspace, resource_id: str, phrases: Sequence[str], *, limit: int = 20,
) -> dict[str, tuple[int, ...]]:
    """Pages whose text layer contains each phrase (ascending, at most ``limit`` each).

    All phrases share one pass over the book (about 16-18 s for a 400-page textbook).
    """
    check_resource_id(resource_id)
    checked = _check_search_arguments(phrases, limit, resource_id)
    resource = resolve_resource(workspace, resource_id)
    needles = {phrase: normalize_for_search(phrase) for phrase in checked}
    hits = _scan_pages(resource, needles, limit)
    return {phrase: tuple(pages) for phrase, pages in hits.items()}
