"""M49 textbook-toc public port; see contracts/textbook_toc.md.

Module M49 (``docs/模块地图.md``). Public functions:

* :func:`build_toc` - find the contents pages, parse them into entries, find the offset between
  printed and PDF page numbers and sample-check it, then store the index under
  ``staging/textbook_toc/``;
* :func:`read_toc` / :func:`toc_entries` - the stored index, only when it is for the current
  PDF; ``toc_entries`` gives usable (verified) entries in the shape of M48's ``outline_entries``;
* :func:`entry_range` - the PDF page interval a chosen entry covers.

Page text comes only from M48's public ``read_pages`` (through the ``source`` seam). Only public
ports of M0 (workspace), M2 (ledger), M13 (atomic write) and M48 are used.
"""

from __future__ import annotations

import time
from typing import Sequence

from ky.textbook_text import OutlineEntry
from ky.workspace import Workspace

from .checks import (
    check_max_seconds, check_offset, check_resource_id, check_source, check_toc_pages,
    check_toc_pages_within,
)
from .errors import CODE_BAD_ARGUMENT, TextbookTocError
from .locate import Located, TocPages, find_toc_pages, read_given_pages
from .model import (
    REASON_OUT_OF_RANGE, STATUS_INCOMPLETE, STATUS_UNVERIFIED, STATUS_VERIFIED, ParseIssue,
    ParseResult, TocBuildResult, TocIndex,
)
from .parse import TOC_MIN_ENTRIES_PER_PAGE, parse_toc
from .resource import Resource, resolve_resource
from .source import Clock, PageFetcher, PageSource, default_source
from .store import (
    build_lock, index_path, lock_wait_limit, now_text, read_index, write_index,
)
from .verify import VerifyOutcome, verify_offset

__all__ = ["build_toc", "entry_range", "read_toc", "toc_entries"]

# More than this share of unresolved or dropped items means the contents were only partly
# understood; the index is still written, but not offered as complete (so a caller never plans
# on a table that is missing a third of its lines).
UNUSABLE_RATIO = 0.3

NOTE_TOO_FEW_ENTRIES = "too_few_entries"
NOTE_TOO_MANY_UNRESOLVED = "too_many_unresolved"
NOTE_CHECK_PAGES_MISSING = "check_pages_missing"
NOTE_TOC_PAGE_UNREADABLE = "toc_page_unreadable"


def _place_entries(
    parse: ParseResult, offset: int | None, page_count: int,
) -> tuple[tuple[OutlineEntry, ...], tuple[int, ...], tuple[ParseIssue, ...]]:
    """Entries with PDF pages; those outside the book move to ``dropped`` (out_of_range)."""
    if offset is None:
        return (), (), parse.dropped
    entries: list[OutlineEntry] = []
    printed: list[int] = []
    out_of_range: list[ParseIssue] = []
    for entry in parse.entries:
        page = entry.printed_page + offset
        if 1 <= page <= page_count:
            entries.append(OutlineEntry(entry.display_title(), page, entry.depth))
            printed.append(entry.printed_page)
        else:
            out_of_range.append(
                ParseIssue(entry.number, entry.title, entry.printed_page, REASON_OUT_OF_RANGE))
    return tuple(entries), tuple(printed), (*parse.dropped, *out_of_range)


def _incomplete_reasons(parse: ParseResult, dropped: Sequence[ParseIssue],
                        toc: TocPages) -> list[str]:
    """Why a sampled-and-passed index is still not usable (empty when it is)."""
    toc_page_count = toc.last - toc.first + 1
    # A contents page that could not be read leaves a hole the entry count cannot show.
    reasons = [f"{NOTE_TOC_PAGE_UNREADABLE}:{page}" for page in toc.unreadable]
    if len(parse.entries) < toc_page_count * TOC_MIN_ENTRIES_PER_PAGE / 2:
        reasons.append(NOTE_TOO_FEW_ENTRIES)
    items = len(parse.entries) + len(parse.unresolved) + len(parse.dropped)
    if items and (len(parse.unresolved) + len(dropped)) / items > UNUSABLE_RATIO:
        reasons.append(NOTE_TOO_MANY_UNRESOLVED)
    return reasons


def _assemble(
    resource: Resource, located: Located, parse: ParseResult, outcome: VerifyOutcome,
    fetcher_notes: Sequence[str],
) -> TocBuildResult:
    toc = located.pages
    entries, printed, dropped = _place_entries(parse, outcome.offset, resource.page_count)
    reasons = _incomplete_reasons(parse, dropped, toc)
    verified = outcome.offset is not None and not reasons
    index = TocIndex(
        resource_id=resource.resource_id, source_key=resource.source_key,
        toc_pages=(toc.first, toc.last), offset=outcome.offset, entries=entries,
        printed_pages=printed, verified=verified, checks=outcome.checks,
        unresolved=parse.unresolved, dropped=dropped, built_at=now_text(),
    )
    notes = (*located.notes, *outcome.notes, *reasons, *fetcher_notes)
    return TocBuildResult(index, STATUS_VERIFIED if verified else STATUS_UNVERIFIED, notes)


def _build_locked(
    workspace: Workspace, resource: Resource, fetcher: PageFetcher,
    toc_pages: tuple[int, int] | None, offset: int | None,
) -> TocBuildResult:
    located = (read_given_pages(fetcher, *toc_pages) if toc_pages is not None
               else find_toc_pages(fetcher, resource.page_count))
    if located.pages is None:
        return TocBuildResult(None, located.status, (*located.notes, *fetcher.notes()))
    parse = parse_toc(located.pages.texts)
    outcome = verify_offset(
        fetcher, parse.entries, located.pages.last, resource.page_count, offset,
    )
    if outcome.incomplete:
        notes = (*located.notes, NOTE_CHECK_PAGES_MISSING, *fetcher.notes())
        return TocBuildResult(None, STATUS_INCOMPLETE, notes)
    result = _assemble(resource, located, parse, outcome, fetcher.notes())
    # Computed first, written last: a failed write leaves the previous index as it was.
    write_index(index_path(workspace, resource.resource_id), result.index)
    return result


def build_toc(
    workspace: Workspace, resource_id: str, *, toc_pages: tuple[int, int] | None = None,
    offset: int | None = None, source: PageSource | None = None,
    max_seconds: float | None = None, clock: Clock = time.monotonic,
) -> TocBuildResult:
    """Build (or rebuild) the index of one ledger resource.

    ``toc_pages`` ``(first, last)`` and ``offset`` are PDF page numbers / the PDF-minus-printed
    page difference when the caller knows them; otherwise both are found. ``source`` and
    ``clock`` are the test seams (the default source is M48's ``read_pages``).
    """
    started = clock()
    check_resource_id(resource_id)
    budget = check_max_seconds(max_seconds, resource_id)
    checked_pages = check_toc_pages(toc_pages, resource_id)
    checked_offset = check_offset(offset, resource_id)
    check_source(source, resource_id)
    resource = resolve_resource(workspace, resource_id)
    if checked_pages is not None:
        check_toc_pages_within(checked_pages, resource.page_count, resource_id)
    path = index_path(workspace, resource_id)
    timeout = lock_wait_limit(budget, clock() - started)
    with build_lock(path.parent, resource_id, timeout):
        fetcher = PageFetcher(
            source if source is not None else default_source(workspace, resource_id),
            clock, started, budget,
        )
        return _build_locked(workspace, resource, fetcher, checked_pages, checked_offset)


def read_toc(workspace: Workspace, resource_id: str) -> TocIndex | None:
    """The stored index; ``None`` when there is none or it is for another version of the PDF.

    A damaged file is a contract error, not ``None``.
    """
    check_resource_id(resource_id)
    resource = resolve_resource(workspace, resource_id)
    index = read_index(index_path(workspace, resource_id), resource_id)
    if index is None or index.source_key != resource.source_key:
        return None
    return index


def toc_entries(workspace: Workspace, resource_id: str) -> tuple[OutlineEntry, ...]:
    """Entries of a verified index (PDF pages, like ``outline_entries``); else an empty tuple."""
    index = read_toc(workspace, resource_id)
    if index is None or not index.verified:
        return ()
    return index.entries


def _check_entry_range_args(entries: object, index: object, page_count: object) -> None:
    if not isinstance(entries, (list, tuple)):
        raise TextbookTocError("entries must be a sequence", "entries", CODE_BAD_ARGUMENT)
    if not isinstance(index, int) or isinstance(index, bool) or not 0 <= index < len(entries):
        raise TextbookTocError("index must name one of the entries", "index", CODE_BAD_ARGUMENT)
    if not isinstance(page_count, int) or isinstance(page_count, bool) or page_count < 1:
        raise TextbookTocError(
            "page_count must be a positive integer", "page_count", CODE_BAD_ARGUMENT,
        )


def entry_range(
    entries: Sequence[OutlineEntry], index: int, page_count: int,
) -> tuple[int, int]:
    """PDF pages ``(first, last)`` covered by ``entries[index]``.

    It starts at the entry's page and ends at the page of the next entry that is not deeper
    (the same page is allowed); with no such entry it ends at ``page_count``. Choosing a chapter
    therefore covers the whole chapter, not just its first page.
    """
    _check_entry_range_args(entries, index, page_count)
    chosen = entries[index]
    end = page_count
    for following in entries[index + 1:]:
        if following.depth <= chosen.depth:
            end = following.page
            break
    return chosen.page, max(end, chosen.page)
